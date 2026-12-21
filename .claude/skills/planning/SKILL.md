---
name: planning
description: Planning conventions -- how to structure implementation plans, phase breaks, and what every plan must include. Apply when creating or reviewing an implementation plan in Plan Mode or before starting a multi-step task.
---

# Planning

## Start from the approved design note

Before planning work for a GitHub issue, look for its design note in the review ledger (format: `~/.claude/shared/review-ledger-format.md`; the ledger is `$(git rev-parse --path-format=absolute --git-common-dir)/review-ledger/issue-<n>.md`).

- **Approved note:** the plan must conform to it. Cite the note's sections in each phase. A phase that needs to depart from the note is a decision point: stop and ask, and record the answer as a ledger decision.
- **No note, or a draft:** check the ticket against the trigger criteria in `.claude/design-review.md`. If any apply, tell the user and recommend running `/design-ticket <n>` before planning. Plan without a note only if the user says to.
- **Status `not-warranted`:** plan as usual.

## Structure plans in small, reviewable phases

Break every plan into phases that each leave the code working and can be reviewed on their own. By default a ticket's phases land as one commit per phase on the ticket's branch, and the ticket ships as a single PR once all phases are done and reviewed. Use separate PRs only when the user asks. At the end of each phase, stop and discuss with the user, unless they have already approved running the phases in sequence (see "Communicate the plan before executing"):

- Does this phase's commit stand on its own (`make test` passes, nothing half-wired)?
- What does testing look like for this phase?
- Should the next phase start now?

Don't plan one large undifferentiated change: each phase is one logical concern. If a ticket is too big for one PR, raise splitting it into separate tickets.

## Every plan must include as first-class items

These are not afterthoughts -- plan for them explicitly in the phase where the code changes:

- **Tests** -- what new tests are needed, what existing tests need updating, and what the red/green strategy is (write the failing test first, then make it pass).
- **Documentation** -- inline docblocks, README sections, or project docs that need updating. If you're changing behavior, docs change too.

If a phase has no test or doc component, call that out explicitly and explain why -- don't silently omit them.

## Clean up as you go

When working in a code path, leave it better than you found it. This is especially important in legacy code where hygiene has drifted. As part of every phase, look for and fix:

- Missing or stale docblocks on touched functions and classes
- Dead code, unused imports, commented-out blocks in the modified file
- Magic literals that should be named constants
- Formatting inconsistencies in touched lines

Scope cleanup to the code path being modified -- don't expand into unrelated files. These small cleanups need no approval as long as they don't change behavior. The goal is incremental improvement, not a full audit.

## Surface existing issues during execution

As you work through a plan, you will encounter existing bugs, tech debt, or design problems adjacent to your change, including missing null checks or error handling. Don't silently work around them or fix them without discussion. For each one:

1. Stop and describe what you found.
2. Ask the user: fix it now (in this phase or a new phase), or create a ticket and move on?
3. If ticketing: note it clearly in the PR description so it doesn't get lost.

Never silently absorb scope. Apart from the cleanups listed above, every unplanned fix is a decision point.

## Consult existing documentation first

Before analysing code first analyse existing design documents.  Only analyse code if you need
to clarify finer points that are ambiguous in the documentation in order to formulate the plan.

## Reuse discovery (required before coding each phase)

Each implementation phase must start with:

1. Grep / search for existing helpers, codecs, fixtures, and patterns for the operations in that phase.
2. Note in the plan: **reuse** (what), **extend** (how), or **extract** (new module and why nothing existing fits).
3. Identify the **canonical layer** for any new shared code (`concepts/`, `serialization/`, neutral test fixtures, etc.).

If the plan skips this, call that out and justify it. See `.claude/rules/implementation-quality.md` for the full implementer checklist.

## Communicate the plan before executing

Before starting any phase, confirm the user has seen and approved the plan for that phase. Don't begin implementation while the plan is still being discussed. A plan that isn't agreed on is just a guess.

When the user invokes `/implement_plan` or `/address` on a plan, that approves every phase in the scope they gave: run them in sequence without stopping between phases. Still stop for a blocker or a departure from the plan or its design note.