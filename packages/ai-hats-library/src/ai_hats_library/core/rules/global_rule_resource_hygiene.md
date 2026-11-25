---
schema_version: 1
type: prompt
block: RULES
heading: global_rule_resource_hygiene
---

# Resource Hygiene

- Prefer `/tmp/` for temporary work; delete temp artifacts you create before reporting done (if the user may inspect them, leave under `/tmp/` and surface the path).
- Keep cleanup idempotent (`rm -rf <path> || true`).
