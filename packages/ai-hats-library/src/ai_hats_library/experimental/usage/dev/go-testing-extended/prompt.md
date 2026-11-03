---
schema_version: 1
type: prompt
block: body
---
## GO TESTING (EXTENDED)

stretchr/testify for assertions, mocking, and suite organization.
Use `assert` for non-fatal checks, `require` to abort the test on
failure. Embed `mock.Mock`, always call `AssertExpectations(t)`.