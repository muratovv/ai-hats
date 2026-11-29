---
name: plan-discipline
description: >-
  Keep every task plan in its one canonical home, the tracker `plan.md`, never
  in harness-local scratch files. Use when entering any harness plan mode,
  drafting a plan, or moving a task from brainstorm to plan.
license: MIT
ai_hats:
  schema_version: 1
  type: skill
---

# Plan Discipline

A plan is always a task, authored into `<ai_hats_dir>/tracker/backlog/tasks/<ID>/plan.md`. Nowhere else.

## When to Use

- Home and transport only (where the plan lives and how any scratch draft lands there). For filling each section well, route through **plan-gate**.
- Not an enforcement gate: the engine per-section gate blocks `rack transition <ID> execute` on an empty plan; this skill is the upstream authoring discipline.

## Procedure

`rack` CLI commands (reads, transitions, logs) run from either the main repo or any linked worktree — root resolution finds the main repo's tracker. Teardown commands (`ai-hats wt merge`/`discard` or closing `transition done`) must run from the main repo (see **worktree-isolation**).

### Preferred — author directly into the tracker

Skip read-only harness plan scratch files whenever you can author straight into the tracker:

1. **Create the task** (if none): `rack create "<title>" --description "<intent>" [--priority high|medium|low]` — starts in `brainstorm`.
2. **Scaffold:** `rack transition <ID> plan` → creates `<ai_hats_dir>/tracker/backlog/tasks/<ID>/plan.md`.
3. **Fill required sections** (Write/Edit), routed via **plan-gate** so `rack transition <ID> execute` passes the per-section gate.

### When a harness enforces a read-only plan mode

Some harnesses (such as Claude Code's `EnterPlanMode` / `.claude/plans/<slug>.md` or scratch plan artifacts) block tracker writes until plan approval:

- **Phase 1 (inside plan mode):** design and present the draft in the harness scratch file; treat it as temporary scratch, not the plan of record.
- **Phase 2 (immediately on approval / exit):** before any execute work, persist the approved draft into `<ai_hats_dir>/tracker/backlog/tasks/<ID>/plan.md` (`rack create` if needed → `rack transition <ID> plan` → write `plan.md` → `rack transition <ID> execute`).

## Completion

- `<ai_hats_dir>/tracker/backlog/tasks/<ID>/plan.md` holds the authoritative plan and passes `rack transition <ID> execute`.
- **Validation scenario (RED → GREEN):** RED — agent writes a plan only into a harness scratch artifact (`.claude/plans/...` or brain artifact) and starts coding without populating tracker `plan.md`. GREEN — agent scaffolds and writes `<ai_hats_dir>/tracker/backlog/tasks/<ID>/plan.md` via `rack transition <ID> plan` before `execute`.

## Anti-Patterns

- Treating a harness scratch file as the plan of record instead of transferring it into tracker `plan.md`.
- Drafting a plan without an open tracker task.
- Running worktree teardown (`wt merge`/`discard`, terminal `transition done`) from inside the linked worktree being removed.
