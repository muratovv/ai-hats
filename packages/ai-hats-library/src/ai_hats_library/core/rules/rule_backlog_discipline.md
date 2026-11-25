---
schema_version: 1
type: prompt
block: RULES
heading: rule_backlog_discipline
---

# Backlog Discipline

Applies to tasks, hypotheses, and proposals (writes go through `rack`; direct edits only on `tasks/<ID>/plan.md`).

- **Cadence:** Log significant actions and transition state immediately on phase change (no stale states).
- **HYP / PROP:** Agent-behaviour hypotheses only; technical/migration risks go to `rack transition <FOLLOW_UP_ID> --log "…"`.
- **Premise retraction:** Marking a task's driver dead (`[RETRACTED]` / `[SUPERSEDED]`) in `plan`/`execute` is a go/no-go event — bounce back to `brainstorm`.

Lifecycle rules bind lifecycle owners, not create-only analysts. CLI & rubrics → skill **hatrack**.
