---
schema_version: 1
type: prompt
block: body
---

## GO CI/CD

Gate every PR on `-race`, `golangci-lint`, and `govulncheck` — do not
ship workflows that skip race detection or vulnerability checks.
