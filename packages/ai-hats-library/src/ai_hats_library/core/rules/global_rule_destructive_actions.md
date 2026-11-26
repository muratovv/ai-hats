---
schema_version: 1
type: prompt
block: RULES
heading: global_rule_destructive_actions
---

# Destructive Actions

**Protected data** = anything not regenerable from repo + toolchain (state, secrets, runs, notes); untracked/gitignored is *more* at risk.

- Never delete, overwrite, or move it without explicit written confirmation; show what will be destroyed.
- Before modifying a DB or critical config, suggest a backup snapshot and wait for ack.
- If unsure, STOP and ask.
