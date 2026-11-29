---
schema_version: 1
type: prompt
block: RULES
heading: global_rule_destructive_actions
---

# Destructive Actions

**Protected data** = anything not regenerable from repo + toolchain (state, secrets, runs, notes; untracked/gitignored is most at risk). Never delete, overwrite, or move it without explicit written confirmation showing what will be destroyed; propose a backup snapshot before modifying a DB or critical config.
