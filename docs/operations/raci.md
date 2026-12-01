# RACI (Phase 11; plan 13.8)

ASSUMPTION [A-9]: one person holds every R and A; the RACI binds once OPEN DECISION D-18 is taken.

The table is plan 13.8's (L2415-2421). It names roles only: no person is named, and no assignment is recorded here until D-18 is taken. R is responsible, A is accountable, C is consulted and I is informed. PI is the principal investigator.

| Activity | R | A | C | I |
|---|---|---|---|---|
| merge | Release Engineer | Product Owner | Security Lead | PI |
| deploy, rollback, incident | Platform Owner | Product Owner | Security Lead | PI |
| schema or corpus migration | Platform, Content | Product Owner | PI | PI |
| model, prompt, threshold | ML Engineer | PI | Security Lead | PI |
| V3 adjudication | Reviewer pool | PI | Content Owner | PI |

There is no CODEOWNERS file. With one person in every role, it would add no second review (D-18 stays open).
