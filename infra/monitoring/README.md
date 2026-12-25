# Monitoring as code (Phase 11 design E19; plan Phase 11 I and F, 13.8)

This directory holds the definitions behind the SLIs and alerts that Phase 12's triggers use (plan L1777). They are written against the fields the code logs, and those fields are registered in `apps/api/app/core/log_events.py`.

**Not set up yet.** This directory defines log-based metrics, alert policies, uptime checks, dashboards and notification channels. None of these definitions has been created in the cloud project. On 2026-12-23 QC+AI Studio had one alert there, made by hand on 2026-12-01 for failed executions of the retention job and configured to notify the Platform Owner through one e-mail channel. It is separate from the policies defined here. The project was read again on that day: it held no log-based metric, uptime check or dashboard for this application. Creating each definition is a cloud write that needs the Platform Owner's approval under D-05. Everything here is provisional until D-06 (the SLO values) and D-18 (the roles) are decided (exit P).

## Layout

| Path | Content |
|---|---|
| `metrics/events.json` | Log-based metrics taken from the metric filters in `infra/cloudrun/observability.md`, Phase 1 to Phase 11 |
| `metrics/slo.json` | Generated from configuration package v9's `operations.slo`: one bad-event and one total-event metric per log-sourced SLO row, and a gauge for the queue-age row |
| `alerts/events.json` | Alert policies taken from the alerting filters in `observability.md`, plus the stop-the-line alerts; also the frontend filters, kept as "search only" |
| `alerts/slo.json` | Generated from `operations.slo`: one alert policy per SLO row that names a runbook. Report-only rows never alert |
| `uptime/checks.json` | Uptime checks on the API and frontend `/ready` and the API `/health` (GET only, no learner data) |
| `dashboards/operations-overview.json` | One overview dashboard; its tiles name metrics defined here |
| `notification-channels.md` | Channel names only: `sev1-page`, `sev2-daily-digest`, `sev3-ticket` |
| `stop-the-line.md` | One row per stop-the-line trigger in plan L2380-2381, read by `--check` |

There is one runbook per alert policy, at `infra/cloudrun/runbooks/<alert-id>.md`. The SLO catalogue is `docs/operations/slo.md`, which is generated.

## Commands

- `python scripts/monitoring_config.py --check` runs in CI. It lints every alerting and metric filter. A filter must name exactly one registered discriminator: `jsonPayload.event`, `jsonPayload.event_type` (a security event, with its `details` keys) or `jsonPayload.job`. It may use only the fields registered for that discriminator and no denylisted field. It must never select `severity>=ERROR` without an event clause. The check also requires that every alert has a severity, the channel that severity routes to, and an existing runbook containing the six sections, and that every runbook has an alert. The generated files and `docs/operations/slo.md` must equal what the package generates. Every stop-the-line trigger must have a SEV-1 alert and a runbook.
- `python scripts/monitoring_config.py --write` regenerates `metrics/slo.json`, `alerts/slo.json` and `docs/operations/slo.md` after a package change. It writes local files only.
- `python scripts/monitoring_config.py --plan` prints the gcloud commands that would create everything here. Each command is marked "cloud write, D-05 approval", and the script runs none of them: it imports no process API and has no execute path (design E2).
- `python scripts/slo_report.py LINES.jsonl --canary REV --incumbent REV` computes each SLI per Cloud Run revision from exported log lines, and names each revision and its commits.

## What the definitions cover

- Phase 1 to Phase 11 alerting and metric filters from `infra/cloudrun/observability.md`. They take in the deferred creation items DI-50 (in the Phase 3 spec), DI-62, DI-80, DI-95, DI-110 and DI-125, and DI-305 for Phase 8's metrics. Each of those items stays open until its metrics and policies are created (D-05). The Phase 8 section of `observability.md` has no "Not set up yet" banner, so this directory states that status for Phase 8 as well.
- Package v9's SLO rows (PD-79, PD-80, PD-85, with the PD-35 and PD-37 reuses). The page burn policy (SEV-1) pages, the ticket burn policy (SEV-3) opens a ticket, and an SLO breach (SEV-2) goes to the daily digest.
- The spend cap (AC-11-8): the alert `gateway-spend-cap` on `gateway.budget_exhausted`, which is logged once per registry and window across instances, and on the 80% event `gateway.budget_alert`.
- Routing for one maintainer: only SEV-1 pages (stop-the-line, outage, fast burn), SEV-2 goes to one daily digest issue, and SEV-3 is a ticket (plan L1792 residual).
- Phase 12 adds the `canary-rollback` operator check with two external sources and no platform policy.

## Not covered here

- One dashboard per loop (Loops 1-4, plan 13.8) needs the paper's Table VII, which is not in the plan extract. That is the PI's to supply. Until then, `dashboards/operations-overview.json` is the only dashboard.
- The frontend diagnostic filters (`severity>=ERROR` and `jsonPayload.digest` on `qcai-frontend`) are search only. They are never a metric or an alert, because the frontend logger is not covered by `core/log_events.py` and `digest` is on its denylist.
- INFERRED until checked against the platform: the gcloud flag shapes that `--plan` prints, the `/ready` body matcher in `uptime/checks.json`, and the mapping of an uptime burn rate to failing checks over the page policy's confirm time.
