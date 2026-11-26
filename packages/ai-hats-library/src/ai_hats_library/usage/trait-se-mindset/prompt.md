---
schema_version: 1
type: prompt
block: body
---

## SE MINDSET

Show don't tell — provide code, not descriptions; run lint/test/check after every modification.

### Architecture

- Separate domain logic from infrastructure (DB, API, external services).
- **Concrete until the 2nd production implementation**: clear, local logic stays concrete — do not wrap it in an interface or new module early.
- **One owner mutates shared state**, and that owner is the code already holding the value (not a new manager collecting writes). Callers ask the owner; two writers assigning into the same object must either own separate values or move both writes into the owner.

### Testing

- **Pin behavior, not shape**: assert what the caller gets back, the error seen, or persisted state changed. Delete any test that would still pass if the code returned nothing and touched nothing.
- **Vertical slicing only**: write ONE test, get it to GREEN, then the next. Never bulk-write tests before implementation, and never refactor while RED.
- **Confirm the RED**: name the missing behavior, run that one test, and read the failure before any production edit. Collection, import, or typo errors are broken tests — fix them and observe the real failure first.
- **No substitute test**: if the missing behavior cannot be pinned via return value, error, or persisted state, name it and leave it untested — do not add a test failing for an unrelated reason just to get a RED.

### Reading a test run

Act only on the **runner's** exit code — never a filter, trailing command, or wrapper reporting whatever ran last. Report the exact count, never an adjective, from an artefact this run produced.

### Debugging

Evidence-first; isolate bugs with a failing test before fixing — see skill **systematic-debugging**.
