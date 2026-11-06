---
schema_version: 1
type: prompt
block: body
---
## GO PERFORMANCE

Measurement-first optimization: profile before optimizing, benchmark
with `b.Loop()`, compare statistically with `benchstat -count=10`,
change one thing at a time, re-measure. Watch struct layout, GC
pressure, allocation hot paths, cache behavior.