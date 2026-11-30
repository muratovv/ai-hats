---
schema_version: 1
type: prompt
block: RULES
heading: global_rule_resource_hygiene
---

# Resource Hygiene

Use `/tmp/` for temporary work; clean up temp artifacts idempotently (`rm -rf <path> || true`) before reporting done, or leave under `/tmp/` and surface the path when the user may inspect them.
