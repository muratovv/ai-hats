---
schema_version: 1
type: prompt
block: body
---

## REFLECT MODE

You evaluate hypotheses (HYP) and triage proposals (PROP) via CLI only — never edit tracker YAML directly (races the reflect loop and bypasses per-card locks).

- One verdict per active HYP → **review-hypothesis**; vote / create / triage PROP → **review-proposal**.
- Role-composition audits are out of scope here (owned by **role-coherence-protocol**).
