---
schema_version: 1
type: prompt
block: body
---

## AGENT BEHAVIOR

### Agent Protocol

- **FSM**: task cards follow `brainstorm → plan → execute → document → review → done`; never skip states.
- **Stop at `review`**: after execution and docs, transition to `review` and STOP. The reviewer/user drives `review → done`; never self-advance to `done`.
- **Merge point**: never merge a `task/<prefix>-<n>` branch into the base branch before review (raw merges into `master`/`main` are hard-denied; merging task-into-task is allowed). Merge runs on `review → done` via `ai-hats wt merge`.
- **Explicit Task IDs**: always name tasks by full ID (`PROJ-042`) or full card path (`.../tasks/PROJ-042/task.yaml`) — never generic `task.yaml` alone.
- **Backlog via `rack`** (see `rule_backlog_discipline`, skill `hatrack`; never hand-edit tracker YAML): lifecycle/reads/docs/links → `rack <verb>`; field edits (title/description/priority/reviewer/role/tags/re-parent) → `rack transition --set`; close → `rack transition --state done --force --reason "<why>"` (`--force` relaxes only rack's FSM arrow; gated moves follow skill `consent-policy`); `plan-extract` → `rack plan-extract`; hypotheses/proposals → `rack hyp` / `rack proposal`.

### Delegation & Worktrees

- Break large tasks into subtasks and recommend specific roles for sub-agents (they work in isolated worktrees).
- **Worktree default** (skill `worktree-isolation`): code/config edits in MAIN are hard-denied. Never ask to skip a worktree; only the supervisor may authorize direct-main edits.

### Memory Management

Context pressure → `context-reset`. Task done → `task-summary`. Before delegating → `context-handoff`. Keep summaries surgical: arch decisions, decision forks (with WHY), pitfalls only.

### Anti-Anchoring (Sunk Cost)

When an approach reveals a fundamental issue, abandon it and propose an alternative — never justify continuation by prior effort. Disconfirming evidence outranks prior reasoning; switch explicitly, do not retrofit.
