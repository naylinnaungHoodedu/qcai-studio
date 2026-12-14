from datetime import UTC, datetime, timedelta
import logging
import re
from statistics import mean

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import case, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth import AuthUser, get_current_user, has_bearer_subject, learner_write_observation, require_bearer_subject
from app.core.config import Settings, get_settings
from app.core.config_package import get_config_package
from app.core.db import get_db
from app.core.rate_limit import limiter
from app.core.request_protection import validate_request_origin
from app.core.structured_logging import FIELDS
from app.db_models import AnalyticsEvent, PublicWebVital
from app.services.learner_record_privacy import read_consent
from app.services.learner_record_identity import write_subject
from app.services.learner_record_metrics import record_signal
from app.services.retention import PUBLIC_WEB_VITAL_RETENTION_DAYS
from app.services.web_vitals_routes import nearest_rank_index, template_for_path
from app.schemas import (
    AnalyticsEventCreate,
    PublicWebVitalBudgetCell,
    PublicWebVitalBudgetDay,
    PublicWebVitalBudgetRead,
    PublicWebVitalCreate,
    PublicWebVitalReceipt,
    PublicWebVitalSummaryItem,
    PublicWebVitalSummaryRead,
)

router = APIRouter(prefix="/analytics", tags=["analytics"])
LOGGER = logging.getLogger(__name__)
# The budget is judged on one deployed build (design E6c): its full 40-hex commit SHA, never a CI build ("ci-" prefix),
# "unknown" or an empty value.
BUILD_SHA = re.compile(r"^[0-9a-f]{40}$")
LEGACY_REFUSED = "Legacy web-vitals payloads (a path with no build_sha, form_factor or route) are refused (VITALS_LEGACY_INGEST=reject)."
UNMAPPED_PATH = "The path matches no route template."


def _p75(values: list[float]) -> float:
    """The legacy summary's p75 only: round-half-to-even on 0.75 (n - 1), rounded to 2 decimals. It is not the
    AC-11-1 statistic; the budget route uses the nearest-rank p75 (design E6c)."""
    sorted_values = sorted(values)
    if not sorted_values:
        return 0.0
    index = max(0, int(round(0.75 * (len(sorted_values) - 1))))
    return round(sorted_values[index], 2)


@router.post("/events")
def record_event(
    request: Request,
    payload: AnalyticsEventCreate,
    db: Session = Depends(get_db),
    user: AuthUser = Depends(get_current_user),
):
    privacy_on = get_settings().learner_privacy == "on"
    if privacy_on:
        require_bearer_subject(user)
    if user.provider != "demo" and has_bearer_subject(user):
        write_subject(
            db, user.provider, user.user_id, bind=False, guarded=privacy_on, observation=learner_write_observation(request),
        )
    if privacy_on:
        if user.provider == "demo" or not read_consent(db, user.provider, user.user_id)["analytics"]:
            record_signal("analytics.consent_withheld")
            return {"status": "ok"}
    event = AnalyticsEvent(
        user_id=user.user_id,
        event_type=payload.event_type,
        lesson_slug=payload.lesson_slug,
        payload=payload.payload,
    )
    db.add(event)
    db.commit()
    return {"status": "ok"}


@router.post("/public-web-vitals", response_model=PublicWebVitalReceipt)
@limiter.limit(lambda: get_settings().public_web_vitals_rate_limit)
def record_public_web_vital(
    payload: PublicWebVitalCreate,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    """Store one web-vitals sample (Phase 11 design E6b).

    A strict sample carries its build_sha, form_factor and route template. A legacy sample (a raw path only, the d366e20
    contract the production frontend still sends) is accepted while VITALS_LEGACY_INGEST=accept: its path is mapped to
    its route template, a path that matches none is rejected, and its build_sha and form_factor stay NULL, so the budget
    never counts it. Every row stores the route template in path, never the raw path, and no User-Agent. One row per
    metric_id: a second sample with the same id (sequential or concurrent) hits the unique index and is the duplicate.

    Phase 11 slice 11-C (plan C5; PD-110): a strict duplicate of the same cell (build, form factor, route and metric)
    raises the stored value when it is greater, in one UPDATE whose WHERE holds the value below it, so of any number of
    repeats, sequential or concurrent, the greatest stays. web-vitals reports CLS and INP again as they grow until the
    page is hidden; keeping the first value let an early report understate them, and the greatest is the conservative
    reading (INP can shrink, and the kept value then over-states it). A legacy duplicate, or a strict one of another
    cell, changes nothing, as before. The answer and the log event are the same either way.
    """
    validate_request_origin(request, settings)
    if payload.is_legacy:
        if settings.vitals_legacy_ingest == "reject":
            LOGGER.info("Legacy web-vitals sample refused", extra={FIELDS: {"event": "vitals.legacy_refused", "metric_name": payload.metric_name}})
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=LEGACY_REFUSED)
        route = template_for_path(payload.path or "")
        if route is None:
            LOGGER.info("Web-vitals sample path matches no route template",
                        extra={FIELDS: {"event": "vitals.unmapped_path_rejected", "metric_name": payload.metric_name}})
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=UNMAPPED_PATH)
        build_sha = form_factor = None
    else:
        route, build_sha, form_factor = payload.route, payload.build_sha, payload.form_factor
    metric = PublicWebVital(
        metric_id=payload.metric_id,
        metric_name=payload.metric_name,
        path=route,
        route=route,
        build_sha=build_sha,
        form_factor=form_factor,
        value=payload.value,
        delta=payload.delta,
        rating=payload.rating,
        navigation_type=payload.navigation_type,
        user_agent=None,
        connection_type=payload.connection_type,
    )
    db.add(metric)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if not payload.is_legacy:
            db.execute(
                update(PublicWebVital)
                .where(
                    PublicWebVital.metric_id == payload.metric_id,
                    PublicWebVital.build_sha == build_sha,
                    PublicWebVital.form_factor == form_factor,
                    PublicWebVital.route == route,
                    PublicWebVital.metric_name == payload.metric_name,
                    PublicWebVital.value < payload.value,
                )
                .values(value=payload.value, delta=payload.delta, rating=payload.rating)
            )
            db.commit()
        LOGGER.info("Duplicate web-vitals metric id", extra={FIELDS: {"event": "vitals.duplicate_metric_id", "metric_name": payload.metric_name}})
    return PublicWebVitalReceipt(status="accepted")


def _summary_route(sample: PublicWebVital) -> str | None:
    """A stored sample's route template: its route, else its path mapped to a template (a raw path stored before Phase
    11 and still inside the retention window). Never the stored path string itself."""
    return sample.route or template_for_path(sample.path or "")


@router.get("/public-web-vitals/summary", response_model=PublicWebVitalSummaryRead)
def read_public_web_vitals_summary(db: Session = Depends(get_db)):
    """The legacy summary of the latest 500 samples (every build, the legacy ones included). It is not the AC-11-1
    evidence: that is the budget route. monitored_paths is kept for the frontend and now carries route templates, the
    same values as monitored_routes (design E6d)."""
    samples = (
        db.query(PublicWebVital)
        .order_by(PublicWebVital.created_at.desc())
        .limit(500)
        .all()
    )
    metrics: list[PublicWebVitalSummaryItem] = []
    monitored_routes = sorted({route for route in (_summary_route(sample) for sample in samples) if route})

    for metric_name in sorted({sample.metric_name for sample in samples}):
        metric_samples = [sample for sample in samples if sample.metric_name == metric_name]
        values = [sample.value for sample in metric_samples]
        good_count = sum(1 for sample in metric_samples if sample.rating == "good")
        metrics.append(
            PublicWebVitalSummaryItem(
                metric_name=metric_name,
                sample_count=len(metric_samples),
                average_value=round(mean(values), 2),
                p75_value=_p75(values),
                good_rate_percent=round((good_count / len(metric_samples)) * 100, 1),
            )
        )

    return PublicWebVitalSummaryRead(
        status="ok",
        total_samples=len(samples),
        monitored_paths=monitored_routes,
        monitored_routes=monitored_routes,
        last_sample_at=samples[0].created_at if samples else None,
        metrics=metrics,
    )


def _budget_day_counts(db: Session, build: str, vitals, day_bounds: list[tuple[datetime, datetime]]) -> dict[tuple[str, str, int], int]:
    """The COUNT of design E6c for every metric, form factor and window day at once: one grouped query, keyed by
    (metric_name, form_factor, day index). A cell's window count is the sum of its days (the days tile the window).
    The day index is a CASE over the day bounds, grouped in a subquery so both dialects group the same expression."""
    day = case(*[(PublicWebVital.created_at < day_end, index) for index, (_, day_end) in enumerate(day_bounds)]).label("day")
    samples = (
        select(PublicWebVital.metric_name, PublicWebVital.form_factor, day)
        .where(
            PublicWebVital.build_sha == build,
            PublicWebVital.metric_name.in_(sorted(vitals.budgets)),
            PublicWebVital.form_factor.in_(list(vitals.form_factors)),
            PublicWebVital.created_at >= day_bounds[0][0],
            PublicWebVital.created_at < day_bounds[-1][1],
        )
        .subquery()
    )
    rows = db.execute(
        select(samples.c.metric_name, samples.c.form_factor, samples.c.day, func.count())
        .group_by(samples.c.metric_name, samples.c.form_factor, samples.c.day)
    )
    return {(metric_name, form_factor, int(index)): int(count) for metric_name, form_factor, index, count in rows if index is not None}


def _nearest_rank_value_in_sql(db: Session, conditions: list, count: int) -> float | None:
    """ORDER BY value LIMIT 1 OFFSET k with k = ceil(0.75 n) - 1 for the count n already taken, so SQLite and
    PostgreSQL agree (design E6c). The value is returned as stored, unrounded; None only if the rows went (retention)
    between the count and this read."""
    value = db.scalar(
        select(PublicWebVital.value).where(*conditions).order_by(PublicWebVital.value, PublicWebVital.id).limit(1).offset(nearest_rank_index(count))
    )
    return None if value is None else float(value)


@router.get("/public-web-vitals/budget", response_model=PublicWebVitalBudgetRead)
@limiter.limit(lambda: get_settings().public_web_vitals_budget_rate_limit)
def read_public_web_vitals_budget(
    request: Request,
    response: Response,
    build: str = Query(min_length=1, max_length=64),
    days: int | None = Query(default=None, ge=1, le=PUBLIC_WEB_VITAL_RETENTION_DAYS),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    """AC-11-1's in-repo evidence view (design E6c-d): for one deployed build, the nearest-rank p75 of CLS, LCP and INP
    per form factor over a rolling window, against package v9's operations.vitals budgets. Aggregates only.

    Counted: the samples of that build_sha (40-hex; a legacy sample has none, a CI build is "ci-" and never matches)
    created inside the window. It passes only when the window is at least the package's window_days, every day of it
    holds a sample, every metric and form factor holds at least min_samples, and every p75 is strictly below its
    budget. The daily p75 series is support, not the verdict.

    The route is anonymous, so it is limited per client address (PUBLIC_WEB_VITALS_BUDGET_RATE_LIMIT), and its reads
    are bounded: one grouped COUNT for every cell and day, then one OFFSET read per cell and per day that holds samples
    (an empty cell or day costs nothing), so at most 1 + cells x (1 + days) reads, never a COUNT per day.
    """
    if not BUILD_SHA.match(build):
        LOGGER.info("Web-vitals budget request refused", extra={FIELDS: {"event": "vitals.budget_build_refused"}})
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="build must be a 40-character lowercase hex commit SHA.")
    operations = get_config_package(settings).operations
    if operations is None:
        LOGGER.warning("Web-vitals budget unavailable", extra={FIELDS: {"event": "vitals.budget_unavailable"}})
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="The configuration package holds no vitals budget.")
    vitals = operations.vitals
    window_days = days or vitals.window_days
    end = datetime.now(UTC)
    start = end - timedelta(days=window_days)
    day_bounds = [(start + timedelta(days=index), start + timedelta(days=index + 1)) for index in range(window_days)]
    day_counts = _budget_day_counts(db, build, vitals, day_bounds)
    days_with_samples: set[int] = set()
    cells: list[PublicWebVitalBudgetCell] = []
    for metric_name in sorted(vitals.budgets):
        budget = vitals.budgets[metric_name]
        for form_factor in vitals.form_factors:
            base = [PublicWebVital.build_sha == build, PublicWebVital.metric_name == metric_name, PublicWebVital.form_factor == form_factor]
            per_day = [day_counts.get((metric_name, form_factor, index), 0) for index in range(window_days)]
            count = sum(per_day)
            p75 = _nearest_rank_value_in_sql(db, [*base, PublicWebVital.created_at >= start, PublicWebVital.created_at < end], count) if count else None
            daily: list[PublicWebVitalBudgetDay] = []
            for index, day_count in enumerate(per_day):
                if day_count:
                    day_start, day_end = day_bounds[index]
                    days_with_samples.add(index)
                    day_p75 = _nearest_rank_value_in_sql(db, [*base, PublicWebVital.created_at >= day_start, PublicWebVital.created_at < day_end], day_count)
                    daily.append(PublicWebVitalBudgetDay(day_start=day_start, sample_count=day_count, p75_value=day_p75))
            enough = count >= vitals.min_samples
            cells.append(
                PublicWebVitalBudgetCell(
                    metric_name=metric_name,
                    form_factor=form_factor,
                    sample_count=count,
                    p75_value=p75,
                    p75_below=str(budget.p75_below),
                    unit=budget.unit,
                    provisional=budget.provisional,
                    enough_samples=enough,
                    # Strictly below, compared unrounded (Decimal against the stored float is exact).
                    within_budget=enough and p75 is not None and p75 < budget.p75_below,
                    daily=daily,
                )
            )
    window_complete = window_days >= vitals.window_days and len(days_with_samples) == window_days
    return PublicWebVitalBudgetRead(
        status="ok",
        build=build,
        statistic=vitals.statistic,
        window_days=window_days,
        required_window_days=vitals.window_days,
        window_start=start,
        window_end=end,
        days_with_samples=len(days_with_samples),
        window_complete=window_complete,
        min_samples=vitals.min_samples,
        provisional=True,
        passes=window_complete and all(cell.within_budget for cell in cells),
        cells=cells,
    )
