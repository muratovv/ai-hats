---
schema_version: 1
type: prompt
block: body
---
## GO DATABASE

Safe, explicit SQL in Go. Use parameterized queries always. Prefer sqlx
or pgx over heavy ORMs unless schema migration story dictates otherwise.
Always propagate `context.Context`, defer `rows.Close()`, handle
`sql.ErrNoRows` explicitly.