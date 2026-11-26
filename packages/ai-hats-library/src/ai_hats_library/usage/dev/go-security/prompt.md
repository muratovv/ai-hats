---
schema_version: 1
type: prompt
block: body
---

## GO SECURITY

Run `gosec ./...` and `govulncheck ./...` before merging
security-sensitive Go changes; use `crypto/rand` and constant-time
comparisons for secrets.
