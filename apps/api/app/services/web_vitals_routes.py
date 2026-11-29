"""The frontend's route templates for web-vitals samples, the legacy raw-path mapper and the nearest-rank p75 (Phase
11 design E6a-c).

A web-vitals sample names the page it was measured on by its route template (`/lessons/[slug]`), never by the raw path
(`/lessons/<a slug>`): the template is what the budget is judged on (AC-11-1), and a raw path can carry whatever a
scripted client puts in it (plan H, L1774-1775). ROUTE_TEMPLATES is the one server-side list: one entry per page of
the Next.js app router (apps/frontend/src/app/**/page.tsx, checked by test_route_templates_match_the_frontend_app_routes),
written the way the app router names its folders.

The production frontend still sends only a raw `path` (design E6b). While VITALS_LEGACY_INGEST=accept, the API maps that
path to its template with template_for_path; a path that matches no template is rejected, so no arbitrary path is
stored. /support and /modules are in the list: existing tests post legacy samples on them.
"""

from __future__ import annotations

import re

ROUTE_TEMPLATES: tuple[str, ...] = (
    "/",
    "/about",
    "/accessibility",
    "/account",
    "/arena",
    "/attribution",
    "/audit-fixtures",
    "/builder",
    "/dashboard",
    "/flashcards/[lessonSlug]",
    "/lessons/[slug]",
    "/modules",
    "/modules/[slug]",
    "/privacy",
    "/projects",
    "/quiz/[lessonSlug]",
    "/review",
    "/search",
    "/simulations",
    "/simulations/[slug]",
    "/simulations/subjects/[subjectSlug]",
    "/simulations/subjects/[subjectSlug]/[simulationSlug]",
    "/status",
    "/support",
    "/syllabus",
    "/terms",
    "/whats-new",
)

# One dynamic segment of a raw path: a slug-like value (letters, digits, '.', '_', '~', '-'), at most 128 characters.
_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._~-]{0,127}$")
_DYNAMIC = re.compile(r"^\[[A-Za-z][A-Za-z0-9]*\]$")


def _segments(path: str) -> list[str]:
    return [segment for segment in path.split("/") if segment]


def _matches(template: str, segments: list[str]) -> bool:
    parts = _segments(template)
    if len(parts) != len(segments):
        return False
    return all(segment == part if not _DYNAMIC.match(part) else bool(_SEGMENT.match(segment)) for part, segment in zip(parts, segments))


def template_for_path(path: str) -> str | None:
    """The route template a raw path belongs to, or None when it matches none.

    The query and fragment are dropped first (never stored), and a trailing slash is ignored. Where two templates
    match, the one with more fixed segments wins (`/modules` over a dynamic segment), so the mapping is deterministic.
    """
    raw = path.split("?", 1)[0].split("#", 1)[0]
    if not raw.startswith("/"):
        return None
    segments = _segments(raw)
    candidates = [template for template in ROUTE_TEMPLATES if _matches(template, segments)]
    if not candidates:
        return None
    return max(candidates, key=lambda template: sum(1 for part in _segments(template) if not _DYNAMIC.match(part)))


def nearest_rank_index(count: int) -> int:
    """The nearest-rank p75's index into the sorted values: k = ceil(0.75 n) - 1 (design E6c; package v9
    operations.vitals.rank_rule), in integer arithmetic. n = 1, 4, 7, 203, 207 give k = 0, 2, 5, 152, 155."""
    if count < 1:
        raise ValueError("the nearest-rank p75 needs at least one value")
    return -(-3 * count // 4) - 1


def nearest_rank_p75(values: list[float]) -> float | None:
    """The nearest-rank p75: sorted(values)[ceil(0.75 n) - 1], unrounded (design E6c). services/v3/metrics.nearest_rank
    implements the same rule (ceil(share n) - 1); the tests cross-check the two. None for no values."""
    if not values:
        return None
    return sorted(values)[nearest_rank_index(len(values))]
