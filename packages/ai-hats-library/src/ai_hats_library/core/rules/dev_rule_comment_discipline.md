---
schema_version: 1
type: prompt
block: RULES
heading: dev_rule_comment_discipline
---

# Comment Discipline

Default to **no comment**. Write one only for the non-obvious **WHY**, in ≤1 line; long rationale belongs in an ADR cited by number, never pasted into source.

```python
# ✅ inline WHY, one-line docstring, ADR ref, forward-only TODO:
lock = FileLock(path)  # flock auto-releases on PID death — no stale cleanup

def materialize_runtime_hooks(session):
    """Write the session's runtime hooks; return the paths written."""

FROZEN_CONTRACT = True  # immutable value contract; see docs/adr/0005
rows = fetch_all()  # TODO(PROJ-123): stream once the cursor API lands

# ❌ cut:
# - restating code/wiring, decorative banners, commented-out code
# - multi-paragraph docstrings retelling task history (use git log -S)
# - provenance ticket IDs (`# PROJ-123`, `Source: PROJ-123`)
# - ownerless `TODO:` (no card = nobody retires it)
# - stale-able counts ("~600 chars", "only caller")
```
