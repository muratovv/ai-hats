---
name: secure-coding
description: >-
  Security standards and semantic validation of parsed LLM output. Use when
  writing or reviewing auth, input handling, external I/O, or structured
  LLM response parsing.
license: MIT
ai_hats:
  schema_version: 1
  type: skill
---

# Secure Coding

Defense-in-depth checklist for untrusted input, external I/O, secrets, and
post-parse semantic validation of structured LLM responses.

## When to Use

Applies when writing or reviewing code touching auth, secrets, untrusted input,
SQL/shell/HTML boundaries, or structured LLM output parsing. Not prompt design
or model selection; language-specific security hooks (such as `py-security-lint`
or Go's `gosec`/`govulncheck`) complement this checklist rather than replace it.

## Checklist

### 1. Input, Parametrization & Least Privilege

- **Entry validation:** Validate all untrusted input at the boundary with strict
  schemas or types.
- **Parametrization:** Always use parameterized queries, argv lists (no
  `shell=True`), and auto-escaping templates — replace raw string concatenation
  for SQL, shell commands, or HTML.
- **Least privilege & defaults:** Grant only minimum required permissions;
  default to HTTPS/TLS and strong password hashing (Argon2, bcrypt).

### 2. Parsed Is Not Validated (Structured LLM Output)

Schema validation (Pydantic, JSON Schema) proves **shape**, not **meaning**.
Treat structured LLM output as untrusted input: run semantic integrity checks
immediately after `model_validate()` / schema parse, before any downstream use,
and **raise loud** (`ValueError` or a domain error — never warn-and-continue):

1. **Input Round-Trip:** Every returned identifier must exist in the input (set
   membership check on IDs and filenames; no invented IDs).
2. **Scope Subset:** Selections from offered candidates satisfy
   `set(output.selected) <= set(input.candidates)`.
3. **Value Bounds:** Scores, ratings, and counts stay within declared ranges
   (`0 <= v <= max`, non-negative, bounded by input size).
4. **Reference Integrity:** Cited paths, symbols, or URLs resolve in the current
   context (`Path(ref).exists()`, AST/lookup).
5. **Semantic Plausibility:** Required fields are non-empty, free of refusal or
   filler boilerplate, and proportional in length to the input.

```python
result = ResponseModel.model_validate(raw)
validate_response_integrity(result, original_input)  # raises on mismatch
```

### 3. SAST, Secrets & Dependencies

- Run available static scanners (`ruff` `S` rules / `bandit`, `gosec`, `tfsec`)
  and dependency audits (`pip-audit`, `npm audit`, `cargo audit`).
- Confirm no secrets, API keys, or private keys appear in source or logs.

## Completion

- Untrusted boundaries are validated and parametrized; least privilege holds.
- Any parsed LLM output runs post-parse semantic checks that raise on failure.
- Relevant SAST / secret checks pass with no unreviewed findings.
- **Validation scenario (RED → GREEN).** RED: an agent parses an LLM review
  payload with `ResponseModel.model_validate(raw)` and forwards a hallucinated
  `bundle_id="002"` downstream (or logs a warning and continues). GREEN: it
  adds an immediate post-parse check verifying `result.bundle_id == expected`
  and raises `ValueError` on mismatch, halting downstream use.

## Anti-Patterns

- **Trusting Pydantic / JSON Schema as a semantic guarantee** — schemas check
  shape, not meaning.
- **Logging a warning and continuing** on invalid LLM output — downstream code
  still consumes garbage.
- **Deferring validation to downstream consumers** — provenance is lost by the
  time failure surfaces.
- **Enforcing invariants only in the prompt** — prompts are suggestions; code
  checks are the contract.
