---
schema_version: 1
type: prompt
block: body
---
## GO OBSERVABILITY

Production observability: structured logging with `slog`, Prometheus
metrics (counters/gauges/histograms), OpenTelemetry distributed
tracing, on-demand pprof + continuous Pyroscope profiling. Compose
log pipelines via samber/slog-multi (sampling → formatting → routing
→ sinks).