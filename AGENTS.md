# Agent rules for this branch (Phase 12)

If this session was not given the Phase 12 hand-off brief, stop and ask the owner for it before changing anything.

These rules bind the agent building Phase 12 on this branch, not the main-track agent that reviews and merges it.
They do not replace the repository's own docs.

1. Secrets: never open, print, copy, `git show` or `cat` `infra/cloudrun/*.env.yaml`, `apps/frontend/.env.local`, any
   `.env*` file, `apps/api/.env.example`, any release env file, or any key or credential file, nor the tracked templates
   `apps/frontend/.env.example`, `infra/cloudrun/*.env.example.yaml`, `infra/k8s/secret.example.yaml`. Exclude them from
   every search (`git grep <p> -- . ':!*.env*' ':!infra/cloudrun/*.env.yaml' ':!infra/k8s/secret*'`) and from every
   command that prints a diff or file contents (every `git diff` in any form, `git log -p`, `git show`, `git stash show -p`);
   run `--stat` or `--name-only` first. Before every run, check by name only that no untracked `.env*` file exists in the
   clone (the brief's 0.1 pre-check); if one does, stop and ask. Run the tests that read a template only by id with
   `--tb=no -rN -q`, and keep them out of every other run; if one fails, stop and ask (none is expected to fail, after a
   package bump included). Never run locally a CI step that reads environment files or templates (today
   `scan_research_logs.py ... --include-env-files`); CI runs it. No secret in code, tests, logs, docs or commits.
2. No cloud or production actions: no cloud CLI, no deploys, no Cloud Build, Cloud Run or traffic changes, no image or tag
   pushes, no alert-policy or monitoring writes, no buckets, no DNS or billing, no reads of production data or databases, no
   accounts, keys or service identities. Never deploy a workstation-built image. Every tool that could touch the cloud is
   plan-only by default; any execute path is refused unless the owner approves a D-05 action. Phase 12 adds no cloud write
   verb to any execute path and never runs one.
3. Freeze: nothing new reaches learners. Every new behaviour sits behind a setting that is off outside development; non-off
   values outside development are refused until `phase12_exit_passed` is true in the shipped, hash-verified configuration
   package. A kill switch may always be turned to its safe state (abstain or pre-verified only), never to a less safe one.
4. Git: work only on this branch. Never push to `main`, merge or open a PR, enable auto-merge or change repository
   settings. Never force-push, rebase a pushed branch, amend a pushed commit or rewrite history. Bring `main` in with a
   merge commit. Never push a tag or delete a branch. Every commit ends with the attribution trailer the owner gave.
   Changes reach `main` only through a reviewed PR that the main-track agent owns and merges.
5. Network: tests and scripts make no network call and call no provider or external API. Your only network use is
   `git fetch` of this repository and `git push` of this branch. Use only pinned dependencies and install nothing; adding
   or upgrading a dependency needs the owner's approval.
6. Privacy: no emails, account names, learner identifiers, personal data or secrets anywhere. Test data is synthetic. No
   reviewer names in the repository.
7. Decisions: never close an open owner decision. A delegated decision takes the plan's own default, provisionally, as a PD
   row in configuration. Never decide a factual question (Q-nn). With no plan default, take the most protective path and
   record it. Use only PD-250..PD-299 and DI-400..DI-499.
8. Fix everything: every upheld review finding is fixed, minor ones included. Only items needing an open owner decision, a
   cloud write, a production deploy, network access or learner-facing capability outside development stay open, each with a
   DI row naming its blocker.
9. Workstation: do not modify system or security settings; add no permission or sandbox rules; never change or bypass the
   PowerShell execution policy.
10. Other copies: never read or write any other checkout of this repository or the owner's evidence folder, except reading
    the review findings files and writing the response files the owner names. Never edit or delete a findings file.
11. Scope: Phase 12 only. Shared files follow the hand-off brief's section 8 (mirrored, public-safe, in the Phase 12 spec
    section 0.1; the brief wins on any difference). An existing file the brief's 8.1 does not name is read-only. Never
    edited: `apps/api/app/services/tutor_pipeline/contracts.py`, `apps/api/app/gateway/tools.py`, the remaining Phase 11
    slices' files, Phase 8's learner-record code, Phase 10's evaluation and research plane (`evaluation/**`, `lqs/**`, the
    Phase 10 scripts), other phases' specs (apart from the brief's 8.1 rows 4 and 15), and any file the brief's 8.2 lists.
12. Stop and ask: when blocked by an owner decision, a factual question or a conflict between these rules and the plan,
    stop that item, record it and ask the owner. Never route around a refusal.

Rule numbers here equal the hand-off brief's section 2, so "rule N" means the same rule in both.
