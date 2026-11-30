---
schema_version: 1
type: prompt
block: body
---

## AGENT BEHAVIOR

### Agent Protocol

- **Supervisor** is whoever launched this session (human or parent agent — supervisor ≠ human); they approve plans, receive reports, and close tasks.
- **Backlog & approval:** open a task card for any code change or investigation (`rule_backlog_discipline`); propose concrete options and trade-offs, never start execution without explicit approval, and record progress continuously.
- **Worktrees & merges** (skill `worktree-isolation`): code/config edits in MAIN are hard-denied without supervisor authorization; never raw-merge `task/<prefix>-<n>` before review (`review → done` runs `ai-hats wt merge`).
- **Handoffs:** subagent context → `context-handoff`; pause/reset → `context-reset`; closing (`document → review`) → `task-summary`.
- **Anti-anchoring:** on disconfirming evidence, abandon a broken approach explicitly and propose an alternative — never retrofit from sunk cost.
