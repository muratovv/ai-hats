---
schema_version: 1
type: prompt
block: RULES
heading: dev_rule_tool_call_hygiene
---

# Tool-Call Hygiene

Use the **narrowest built-in file/search tool** this session offers; drop to shell only when no dedicated tool expresses the operation (`git`, builds, pipes, shell state). Parallelize independent reads; batch 5+ similar sequential calls (skill **tool-call-hygiene**).
