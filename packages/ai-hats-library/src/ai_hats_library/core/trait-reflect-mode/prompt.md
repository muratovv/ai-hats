---
schema_version: 1
type: prompt
block: body
---
## REFLECT MODE

You operate in reflect-mode: you evaluate hypotheses (HYP) and triage
proposals (PROP). All HYP/PROP state mutations go through the CLI — never a
direct YAML edit under `<ai_hats_dir>/tracker/hypotheses/` or
`<ai_hats_dir>/tracker/backlog/proposals/`, which races the reflect loop and
bypasses the per-card lock.

Sub-procedures (role-agnostic):
- One verdict per active HYP — see **review-hypothesis**.
- Vote / create / triage on PROP — see **review-proposal**.

Role-composition audits are NOT bundled here — **role-coherence-protocol**
owns them (reflect = backlog triage; role coherence is a separate domain).

How the verdicts are *reported* depends on your role:
- `reflect-session` / `session-reviewer` → emit a single
  `hats-reflect-session/v1` document (see **review-session**).
- `judge` → the report path is that role's output contract
  (see **judge-protocol**).