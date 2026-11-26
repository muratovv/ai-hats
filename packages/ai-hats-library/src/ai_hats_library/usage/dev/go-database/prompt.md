---
schema_version: 1
type: prompt
block: body
---

## GO DATABASE

Parameterize every query, propagate `context.Context`, defer
`rows.Close()`, and handle `sql.ErrNoRows` explicitly. Prefer `pgx` or
`sqlx` over heavy ORMs.
