# CS595 implementation status

> **Dated snapshot of 2026-08-27.** This page is not kept current, and later work is not listed here. For the present state, see the [test strategy](testing/test-strategy.md), the phase specifications in [`docs/architecture/`](architecture/) and the deployment records in [`deploy/records/`](../deploy/records/).

**Updated:** 2026-08-27

Implemented foundations in this change set:

- append-only, idempotent Learner Record operations with maximum/set-union/grow-only-counter/logical-clock-LWW semantics;
- persistent Tutor threads, resolved-query audit data, pedagogical/evidential separation, claim-to-span gate, explicit abstention, and lexical evidence digest fallback;
- production corpus manifest enforcement, public/private corpus policy, and release-package preflight;
- LQS schema/rubric/validator, evaluator primitives, four-arm parity enforcement, CI, ADRs, UML, test strategy, and schema migration.

Not yet evidence of CS595 completion:

- a reviewed populated license register/public corpus manifest and library determination;
- a frozen 120-200 item LQS, full ratings, second-rater subsample, and agreement statistics;
- completed four-arm reports, target-browser E2E, formal accessibility/performance/security reports, IRB determination/usability results; and
- adviser/committee approvals, thesis-equivalent document, and defense artifacts.

This status deliberately preserves the RevB distinction between preliminary code and enrollment-period contribution evidence.
