# Compose an expression in-process

Reach for this only when `ai-hats config show-prompt --role "<expr>"` is not
enough: you want structured `diagnostics`, the full `CompositionPlan` (`prompt`,
`skills`, `hooks`, `trace`), or a library root other than the one cwd implies.

Copy it out of this file, set `EXPR`, and run it with the interpreter of the
checkout whose library you mean to compose. It is not shipped as a module on
purpose — this package carries data, and a `.py` importing `ai_hats` would make
the library depend on the engine that reads it.

```python
from pathlib import Path

from ai_hats.composition_seam import build_preview_payload

EXPR = "<role-or-expression>"

project = Path(".").resolve()
payload = build_preview_payload(project, role=EXPR)

for diag in payload.diagnostics:
    print(f"[{diag.level}] {diag.code}: {diag.message}")

plan = payload.plan
if plan is None:
    print(f"build_preview_payload({EXPR!r}) produced no plan")
    raise SystemExit(1)

print("identity:", plan.identity)
print("blocks  :", [(b.name or "body", [m.name for m in b.members]) for b in plan.prompt.blocks])
print("skills  :", sorted(s.name for s in plan.skills))
print("hooks   :", len(plan.hooks.runtime), "runtime,", len(plan.hooks.external), "external")
print("chars   :", len(plan.prompt.text))
```
