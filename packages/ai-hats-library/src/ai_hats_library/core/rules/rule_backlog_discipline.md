---
schema_version: 1
type: prompt
block: RULES
heading: rule_backlog_discipline
---

# Backlog Discipline

Never hand-edit tracker YAML (direct edits only on `tasks/<ID>/plan.md`); drive tasks, hypotheses, and proposals via `rack` (skill **hatrack**).

- **FSM:** `brainstorm → plan → execute → document → review → done`; never skip states. Advance to `review` when done and STOP — the reviewer drives `review → done`.
- **IDs & cadence:** name tasks by full ID (`PROJ-042`) or full card path; log significant actions and transition immediately on phase change.
- **HYP / PROP:** agent-behaviour hypotheses only; log technical/migration risks on the follow-up task (`rack transition <ID> --log "…"`).
- **Premise retraction:** marking a task's driver `[RETRACTED]` / `[SUPERSEDED]` in `plan`/`execute` bounces the card back to `brainstorm`.
