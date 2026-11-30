---
schema_version: 1
type: prompt
block: body
---

## SE MINDSET

Show don't tell — provide code, not descriptions; run lint/test/check after every modification.

- **Architecture:** separate domain logic from infrastructure; keep logic concrete until the 2nd production implementation; one owner mutates shared state (callers ask the owner).
- **Testing:** pin behavior (return value, error, persisted state), never shape — delete tests that pass on a no-op. Vertical slicing only (one test → RED → GREEN → next; never bulk-write or refactor while RED). Confirm real RED before production edits; if unpinnable, name it instead of writing a substitute test.
- **Test runs & debugging:** act only on the runner's exit code (never a filter/wrapper); report exact counts from this run. Isolate bugs with a failing test first (skill **systematic-debugging**).
