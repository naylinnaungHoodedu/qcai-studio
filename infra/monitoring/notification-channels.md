# Notification channels (Phase 11 design E19)

Names only. No address, phone number or account is recorded here or in any definition. The Platform Owner chooses each channel's address when the channel is created, and that is a cloud write under D-05. **Not set up yet:** none of the three channels below had been created on 2026-12-23. The project then held one e-mail channel for this application, made by hand for the retention alert ([README.md](README.md)).

Routing is set for one maintainer (plan L1792 residual, "alert fatigue with one maintainer"). Only SEV-1 pages. SEV-2 alerts are for one daily digest issue, and each SEV-3 alert is for a ticket. The severities are the ones in plan 13.8 (`docs/operations/incident-process.md`). Each alert in `infra/monitoring/alerts/` names the channel for its severity, and `python scripts/monitoring_config.py --check` enforces the match.

**The channels do not write the issues.** `python scripts/monitoring_config.py --plan` prints three e-mail channels with a placeholder address, and nothing that collects alerts or writes a GitHub issue. The issues are a manual step: the Platform Owner writes them from the e-mails. A separate step that does this automatically does not exist. It would need its own design and approval.

| Channel | Receives | Kind |
|---|---|---|
| `sev1-page` | SEV-1: stop-the-line triggers that have a runtime event (not for a privacy incident or a red main, which have no policy, nor for licensed text in logs, which no policy reads: [stop-the-line.md](stop-the-line.md)), outages and fast burn (the package's page burn policy) | An e-mail that pages the Platform Owner, at an address the Platform Owner chooses |
| `sev2-daily-digest` | SEV-2: integrity alerts, and SLO breaches for the rows that have a breach alert (`docs/operations/slo.md`, "Alert thresholds", lists what each burn row has; none is enabled) | An e-mail for each notification. By hand: one GitHub issue a day that lists that day's SEV-2 alerts |
| `sev3-ticket` | SEV-3: slow burn (the package's ticket burn policy), shadow faults and X5 events | An e-mail for each notification. By hand: a GitHub issue for each alert |

There is no CODEOWNERS file and no second reviewer (D-18). One person holds every role (A-9; `docs/operations/raci.md`).
