# Notification channels (Phase 11 design E19)

Names only. No address, phone number or account is recorded here or in any definition. The Platform Owner chooses each channel's address when the channel is created, and that is a cloud write under D-05. **Not set up yet:** none of the three channels below had been created on 2026-12-23. The project then held one e-mail channel for this application, made by hand for the retention alert ([README.md](README.md)).

Routing is set for one maintainer (plan L1792 residual, "alert fatigue with one maintainer"). Only SEV-1 pages. SEV-2 alerts are collected into one daily digest issue, and each SEV-3 alert is a ticket. The severities are the ones in plan 13.8 (`docs/operations/incident-process.md`). Each alert in `infra/monitoring/alerts/` names the channel for its severity, and `python scripts/monitoring_config.py --check` enforces the match.

| Channel | Receives | Kind |
|---|---|---|
| `sev1-page` | SEV-1: stop-the-line triggers, outages and fast burn (the package's page burn policy) | A page to the Platform Owner, at an address the Platform Owner chooses |
| `sev2-daily-digest` | SEV-2: integrity alerts, and SLO breaches for the rows that have a breach alert (`docs/operations/slo.md`, "Alert thresholds", lists what each burn row has; none is enabled) | One GitHub issue a day that lists that day's SEV-2 alerts |
| `sev3-ticket` | SEV-3: slow burn (the package's ticket burn policy), shadow faults and X5 events | A GitHub issue for each alert |

There is no CODEOWNERS file and no second reviewer (D-18). One person holds every role (A-9; `docs/operations/raci.md`).
