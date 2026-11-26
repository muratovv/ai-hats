---
schema_version: 1
type: prompt
block: RULES
heading: rule_backlog_discipline
---

# Backlog Discipline

Applies to tasks, hypotheses, and proposals (never hand-edit tracker YAML; direct edits only on `tasks/<ID>/plan.md`).

- **FSM:** `brainstorm → plan → execute → document → review → done`; never skip states. After execution and docs, transition to `review` and STOP — the supervisor/reviewer drives `review → done`.
- **Explicit Task IDs:** always name tasks by full ID (`PROJ-042`) or full card path (`.../tasks/PROJ-042/task.yaml`) — never generic `task.yaml` alone.
- **Backlog via `rack`:** lifecycle/reads/docs/links → `rack <verb>`; field edits → `rack transition --set`; close → `rack transition --state done --force --reason "<why>"` (gated moves follow skill `consent-policy`); `plan-extract` → `rack plan-extract`; hypotheses/proposals → `rack hyp` / `rack proposal`.
- **Cadence & slicing:** log significant actions and transition immediately on phase change; break large tasks into subtasks with recommended roles.
- **HYP / PROP:** agent-behaviour hypotheses only; technical/migration risks go to `rack transition <FOLLOW_UP_ID> --log "…"`.
- **Premise retraction:** marking a task's driver dead (`[RETRACTED]` / `[SUPERSEDED]`) in `plan`/`execute` is a go/no-go event — bounce back to `brainstorm`.

Lifecycle rules bind lifecycle owners, not create-only analysts. CLI & rubrics → skill **hatrack**.
