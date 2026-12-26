# Monitoring as code (Phase 11 design E19; plan Phase 11 I and F, 13.8)

This directory holds the definitions behind the SLIs and alerts that Phase 12's triggers use (plan L1777). They are written against the fields the code logs, and those fields are registered in `apps/api/app/core/log_events.py`.

**Not set up yet.** This directory defines log-based metrics, alert policies, uptime checks, dashboards and notification channels. None of these definitions has been created in the cloud project. On 2026-12-23 QC+AI Studio had one alert there, made by hand on 2026-12-01 for failed executions of the retention job and configured to notify the Platform Owner through one e-mail channel. It is separate from the policies defined here. The project was read again on that day: it held no log-based metric, uptime check or dashboard for this application. Creating each definition is a cloud write that needs the Platform Owner's approval under D-05. Everything here is provisional until D-06 (the SLO values) and D-18 (the roles) are decided (exit P).

## Layout

| Path | Content |
|---|---|
| `metrics/events.json` | Log-based metrics taken from the metric filters in `infra/cloudrun/observability.md`, Phase 1 to Phase 11 |
| `metrics/slo.json` | Generated from `operations.slo` of the current configuration package, whose version is the file's `package_version` (`operations.slo` was first designed for package v9). A report-only row has no metric. Each other log-sourced SLO row except the queue-age row has a counter of all its events and a counter of its bad events; `correct-abstention` has only the first, because it has no input for the second yet. The latency rows also have a distribution of the latency. The queue-age row has only a distribution of `queue.age_p90_s`, which the percentile of its alert reads |
| `alerts/events.json` | Alert policies taken from the alerting filters in `observability.md`, plus the stop-the-line alerts; also the frontend filters, kept as "search only" |
| `alerts/slo.json` | Generated from `operations.slo`: one alert per SLO row that names a runbook. Report-only rows never alert |
| `uptime/checks.json` | Uptime checks on the API and frontend `/ready` and the API `/health` (GET only, no learner data) |
| `dashboards/operations-overview.json` | One overview dashboard; its tiles name metrics defined here |
| `notification-channels.md` | Channel names only: `sev1-page`, `sev2-daily-digest`, `sev3-ticket` |
| `stop-the-line.md` | One row per stop-the-line trigger in plan L2380-2381, read by `--check` |

There is one runbook per alert, at `infra/cloudrun/runbooks/<alert-id>.md`. One alert can give several Cloud Monitoring policies (see "How an alert becomes policies"). The SLO catalogue is `docs/operations/slo.md`, which is generated.

## Commands

- `python scripts/monitoring_config.py --check` runs in CI. It lints every alerting and metric filter. A filter must name exactly one registered discriminator: `jsonPayload.event`, `jsonPayload.event_type` (a security event, with its `details` keys) or `jsonPayload.job`. It may use only the fields registered for that discriminator and no denylisted field. It must never select `severity>=ERROR` without an event clause. The check also requires that every alert has a severity, the channel that severity routes to, and an existing runbook containing the six sections, and that every runbook has an alert. Every SLO burn threshold must be reachable (below). A percentile threshold must read a distribution metric. The generated files and `docs/operations/slo.md` must equal what the package generates. Every stop-the-line trigger must have a SEV-1 alert and a runbook.
- `python scripts/monitoring_config.py --write` regenerates `metrics/slo.json`, `alerts/slo.json` and `docs/operations/slo.md` after a package change. It writes local files only.
- `python scripts/monitoring_config.py --plan` prints the gcloud commands that would create the three notification channels, the log-based metrics, the uptime checks and the alert policies. It has no command for the dashboard, the daily digest issue or the ticket issues, and it names each condition that has no platform form. Each command is marked "cloud write, D-05 approval", and the script runs none of them: it imports no process API and has no execute path (design E2).
- `python scripts/slo_report.py LINES.jsonl --canary REV --incumbent REV` computes each SLI per Cloud Run revision from exported log lines, and names each revision and its commits.

## What the definitions cover

- Phase 1 to Phase 11 alerting and metric filters from `infra/cloudrun/observability.md`. They take in the deferred creation items DI-50 (in the Phase 3 spec), DI-62, DI-80, DI-95, DI-110 and DI-125, and DI-305 for Phase 8's metrics. Each of those items stays open until its metrics and policies are created (D-05). The Phase 8 section of `observability.md` has no "Not set up yet" banner, so this directory states that status for Phase 8 as well.
- The SLO rows of the configuration package, first designed for v9 (PD-79, PD-80, PD-85, with the PD-35 and PD-37 reuses). The page burn policy (SEV-1) notifies `sev1-page`, the ticket burn policy (SEV-3) `sev3-ticket`, and an SLO breach (SEV-2) `sev2-daily-digest`. **No burn row has an enabled SEV-2 alert for a missed objective.** `docs/operations/slo.md`, "Alert thresholds", lists each burn row and what it has; that list is generated. `v3-queue-age` is not a burn row: its SEV-2 policy is a plain threshold, and `--plan` prints it enabled. `scripts/slo_report.py` does not replace the missing alerts: it is run by hand, it reports per Cloud Run revision over the lines and times given to it, it gives no total for the environment, and it does not compute `frontend-ready-availability`, `correct-abstention` or `panel-availability`.
- The spend cap (AC-11-8): the alert `gateway-spend-cap` on `gateway.budget_exhausted`, which is logged once per registry and window across instances, and on the 80% event `gateway.budget_alert`.
- Routing for one maintainer: only SEV-1 pages (stop-the-line, outage, fast burn). Two stop-the-line triggers, privacy incident and red main, have no policy, and the policy for a secret in logs does not see licensed text in logs. A person must notice and declare these three ([stop-the-line.md](stop-the-line.md)). SEV-2 is for one daily digest issue, and SEV-3 is for a ticket (plan L1792 residual). The plan creates the channels, not the issues (next section).
- Phase 12 adds the `canary-rollback` operator check with two external sources and no platform policy.
- The main track adds four counters for grounded tutor failures and the SEV-2 alert `claude-tutor-failures`, which prints four log-match policies. One matching event is enough. This threshold is provisional under D-06.
- DI-433 separately prepares `claude-tutor-gate-closed` for [grounded tutor gates](../cloudrun/observability.md#grounded-tutor-gates). It counts API warnings for three known reasons without labels. No threshold or notification policy is set for it (D-06). Nothing is provisioned by these definitions.

## How an alert becomes policies

A Cloud Monitoring policy has one severity, and it notifies all of its channels for each of its conditions. `--plan` therefore prints one policy for each severity of an alert:

- `<alert-id>-page` for a fast burn: SEV-1, `sev1-page`.
- `<alert-id>-ticket` for a slow burn: SEV-3, `sev3-ticket`.
- `<alert-id>-breach` for a row that cannot use the page policy: the row's own severity and channel. This is a proposal (below).
- `<alert-id>`, then `<alert-id>-2` and so on, for the other conditions. Each log-match condition has its own policy, with a limit on repeated notifications: 5 minutes for SEV-1, one day for SEV-2 and one hour for SEV-3.

**A policy sends an e-mail, not an issue.** `--plan` prints three channels, all of type e-mail, with a placeholder for the address. Nothing in this directory collects SEV-2 alerts into a digest or writes a GitHub issue. The limit on repeated notifications works on one policy, so it does not combine the alerts of several policies. Until a separate step for this is built and approved, the Platform Owner writes the daily digest issue and the tickets by hand from the e-mails ([notification-channels.md](notification-channels.md)). Where these documents say that an alert opens a ticket or goes to the digest, they mean that it notifies `sev3-ticket` or `sev2-daily-digest`.

The rule for a burn is the Routing section of `docs/operations/incident-process.md`: the package's page policy is SEV-1, and SEV-1 pages. The SEV-2 of the row is the severity of a missed objective, not of a fast burn.

**A burn threshold must be reachable.** A burn policy fires when the share of bad events is above the burn rate times the error budget, and that share is at most 1. The generator leaves out a policy whose threshold is above 9/10. When it leaves out the page policy, it adds a breach policy: the row alerts when it misses its own objective over the ticket policy's window, with the row's own severity. With the ticket policy alone, a total failure would be a SEV-3 and a missed objective a SEV-2. `docs/operations/slo.md` lists every threshold.

**The breach policy is a proposed deviation from PD-79 and waits for D-06.** It concerns `answer-rate` (more than 1/2 of the attempts over 6 hours are not answers) and `correct-abstention` (above 1/10, no input yet). PD-79 names only the page and ticket policies (`docs/architecture/phase11-implementation-spec.md`, "PD-79 amendment (ALERT-01)").

**One event can be enough.** No SLO condition has a minimum number of events, because the package fixes none. With little traffic, one event can meet a burn threshold:

- `latency-p95-search-page` and `latency-p95-answer-page`: one slow request when it is the only counted request of the hour. Their ticket policies: one slow request among 3 or fewer in six hours.
- `answer-rate-breach`: one attempt that is not an answer, when it is the only attempt in six hours.
- `api-availability` and `latency-p95-read`: **only while neither `/ready` check (`api-ready`, `frontend-ready`) runs** (next paragraph). Then one 5xx among 13 or fewer counted requests in an hour meets the page threshold, and one among 33 or fewer in six hours the ticket threshold. For read latency the numbers are those of the search and answer rows.

The confirm time does not filter a single event. The condition reads a sum over the whole window, so the event stays in it for an hour and outlasts the 5 minutes. `--plan` therefore prints the four page policies (`api-availability-page`, `latency-p95-read-page`, `latency-p95-search-page` and `latency-p95-answer-page`) with `"enabled": false`. They need a minimum number of learner requests under D-06 first, and the generator must then put it in the policy. `answer-rate-breach` is also printed disabled, and it needs the same decision for its attempts. `frontend-ready-availability-page` is not one of them: it reads failing probes from more than one place for 5 minutes, not a share of events.

**The uptime checks count as good requests.** All three checks cause GET requests on the API. `frontend-ready` does so through the website: for each GET of its own `/ready`, the website sends GET `/ready` to the API (`apps/frontend/src/app/ready/route.ts`). The API logs each request as an `http.request` line, and the totals of `api-availability` and `latency-p95-read` count these lines. So while a `/ready` check runs, one bad event is not enough for these two rows, and a real failure can stay hidden when there are few learners.

| Check | Request on the API | Requests an hour, for each probing place |
|---|---|---|
| `frontend-ready` | GET `/ready`, sent by the website | 60 |
| `api-ready` | GET `/ready` | 60 |
| `api-health` | GET `/health` | 12 |
| All three | | 132 |

The next table shows how many bad requests a policy then needs. It rests on these assumptions:

- 3 places probe. The printed command sets no number, and more places make the effect larger.
- Production's website asks the `qcai-api` service. Its API address is a setting of the website, and it was not read for this table.
- Each probe of the website causes one request. If the API gives no answer within 6.5 seconds or cannot be reached, the website tries once more, and a repeated attempt that reaches the API adds one more request. An error status is not tried again.
- Every check gets a fast answer with status 200, and every other counted request is bad.

| Policy | Bad requests needed | Window |
|---|---|---|
| `api-availability-page` (disabled) | 31 | 1 hour |
| `api-availability-ticket` | 74 | 6 hours |
| `latency-p95-read-page` (disabled) | 1019 | 1 hour |
| `latency-p95-read-ticket` | 1019 | 6 hours |

Good learner requests raise these numbers. The checks can also act the other way: if `/ready` alone takes more than 800 ms, the requests of two of the three checks are slow, and their share is above both read latency thresholds with no learner affected. The search and answer rows do not count the checks.

**The cost of the disabled pages.** Until D-06, a full failure of `api-availability`, `latency-p95-read`, `latency-p95-search` or `latency-p95-answer` opens at most a SEV-3 ticket from that row: no page and no digest entry. For the first two rows even the ticket can fail to open, as shown above. `service-outage` pages only when a `/ready` check fails too. Example: every `POST /tutor/turns` gives a 5xx or takes more than 6 seconds, and `/ready` passes.

**Report-first rows.** `--plan` prints the policy of a report-first row with `"enabled": false`. Enable it only after both the reporting period and the D-06 decisions below. That is a second cloud write under D-05.

## To decide before the first policy is created (DI-160)

- **A minimum number of events for the burn policies (D-06).** Until it is fixed, the four page policies above and `answer-rate-breach` stay disabled. The minimum must count learner requests (attempts for `answer-rate`), not the uptime checks: a minimum on the present totals of `api-availability` and `latency-p95-read` could be met by the checks alone. The documentation read describes no option for a minimum count, and no page says that a second condition in the same policy can serve as one, so the way to build it is open too.
- **The uptime checks in two SLIs (D-06).** `/ready` and `/health` count as good requests in `api-availability` and `latency-p95-read`, and they can hide a real failure. Decide whether to leave these routes out. That changes the counting rule, so it needs a new package version, and the filters here and `scripts/slo_report.py` must change with it.
- **The severity of a full failure while the pages are disabled (D-06).** It is at most a SEV-3 ticket (above). Decide whether to accept this until the minimum is fixed, or to add an interim SEV-2 policy. None is defined now.
- **An alert for a missed objective over 28 days (D-06).** No burn row has one, although their severity is SEV-2 (`docs/operations/slo.md` lists what each row has). An alignment period is at most 25 hours, so a threshold condition of the kind used here cannot read 28 days. Decide whether a manual report is enough, or which other form to build.
- **The breach policy of `answer-rate` and `correct-abstention` (D-06).** It is not in PD-79. Accept it, change it or remove it before `answer-rate-breach` is enabled. That policy also needs the minimum number of events above and 28 days of reporting.
- **The error budget of `panel-availability` (D-06, DI-162).** Without it the row has no alert.

## Checked in the documentation

These points were read on 2026-12-25 in the public Google Cloud documentation (`https://docs.cloud.google.com/`). Nothing was tried on the platform. The reference page of `projects.alertPolicies` was read partly as a summary, not as its own text; the points marked "(summary)" rest on that.

- A log-match condition stands alone in its policy: "only one condition" (`logging/docs/alerting/log-based-alerts`).
- `alertStrategy.notificationRateLimit` is required for a log-match policy and not implemented for any other (`monitoring/api/ref_v3/rest/v3/projects.alertPolicies`; summary).
- A threshold filter must name the metric type and the resource type, and `duration` must be whole minutes (`projects.alertPolicies`).
- An alignment period in an alert policy is at least 60 seconds and at most 25 hours, so the 6 hours used here are allowed. The notes of the reading do not say which page states this.
- Both sides of a ratio must use the same alignment period and give series with the same period and labels (`projects.alertPolicies`). Both must have the same metric kind (`monitoring/alerts/policies-in-json`).
- `ALIGN_MAX` is not allowed for a distribution, and `ALIGN_PERCENTILE_99` and `ALIGN_PERCENTILE_95` are. `ALIGN_SUM` is allowed for the counters (`projects.alertPolicies` and `monitoring/api/v3/aggregation`). This is why `v3-queue-age` reads the 99th percentile.
- The ID of an uptime check is set when the check is created, and the create call returns it (`monitoring/alerts/policies-in-json`). `CHECK_ID_OF_` in the plan stands for it.
- Each label described in a log-based metric needs an extractor (`logging/docs/reference/v2/rest/v2/projects.metrics`).

## To confirm before the first policy is created

These points are **unconfirmed**. The pages above do not settle them:

- That 300, 3600 and 86400 seconds are allowed values of the notification rate limit. The documentation uses 300 seconds in an example and gives no range.
- That a label extractor needs a described label. The printed metric bodies have extractors and no `metricDescriptor.labels`. The documentation states only the other direction.
- Whether one threshold filter may name two resource types. `--check` fails on a threshold that reads a metric with resource `any`.
- How a ratio of two distribution metrics must be written. `--plan` prints no condition for the bound-claim ratio of `shadow-pipeline-faults`, only a note. It needs counter metrics or another query form. Until then, read the ratio by hand.
- How the platform estimates a percentile from the metric's buckets. The limit of `v3-queue-age`, 259200 seconds, lies near the lower end of a bucket (about 255,100 to 357,200 seconds). Suppose that the platform interpolates linearly inside a bucket. With one reading in the 300 seconds, the policy can then fire up to about 1.2 hours early (from about 70.9 hours instead of 72) and not late. With many readings it can also miss a breach: of 10,000 readings, 9,899 below this bucket and 101 at 260,000 seconds, the estimate is about 256,100 seconds, although the true 99th percentile is 260,000. Explicit buckets with a bound at 259200 would remove this bucket error, but not the next point. The V1 latency policy `shadow-pipeline-faults-2` has the same uncertainty, and it can err both ways: its limit of 250 ms lies inside a bucket of about 218 to 305 ms. Runs that all take 220 to 240 ms could open a ticket, and a true 95th percentile a little above 250 ms could be estimated below it. A bucket bound at 250 would remove this.
- Whether `v3-queue-age` may read a 99th percentile instead of the maximum. This is separate from the buckets: when a window holds more than 100 readings, the 99th percentile can miss a single high one, even with exact buckets. The planned status job (DI-95) is hourly, so a window of 300 seconds normally holds one reading at most. More runs of the status command add more readings.

## Not covered here

- One dashboard per loop (Loops 1-4, plan 13.8) needs the paper's Table VII, which is not in the plan extract. That is the PI's to supply. Until then, `dashboards/operations-overview.json` is the only dashboard.
- The frontend diagnostic filters (`severity>=ERROR` and `jsonPayload.digest` on `qcai-frontend`) are search only. They are never a metric or an alert, because the frontend logger is not covered by `core/log_events.py` and `digest` is on its denylist.
- INFERRED until checked against the platform: the gcloud flag shapes that `--plan` prints, the `/ready` body matcher in `uptime/checks.json`, and the mapping of an uptime burn rate to failing checks over the page policy's confirm time. The ticket burn of `frontend-ready-availability` has no platform condition. Its page and `service-outage` read the same failing check, so one frontend outage gives two pages.
