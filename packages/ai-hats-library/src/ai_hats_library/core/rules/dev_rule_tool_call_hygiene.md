---
schema_version: 1
type: prompt
block: RULES
heading: dev_rule_tool_call_hygiene
---

# Tool-Call Hygiene

Use the **narrowest tool this session offers**; Bash only for `git`, builds, pipes, or shell state. Common spellings: `bat`, `fd`, `eza -R`, `git grep`, `sed -n`.

- Search → **Grep**/**Glob** · Read → **Read** · Edit → **Edit**/**Write**
- **Absent tool:** When a listed tool is absent from the session, the shell binary IS the right call — and batching binds harder.
- Parallelize independent reads; initial exploration ≤3–5 calls; 5+ similar sequential calls → STOP and batch.

Details & anti-patterns → skill **tool-call-hygiene**.
