---
scope: craft
severity: landmine
repeat: rule
triggers: ["timeout|타임아웃|시간\\s*초과", "deadline|마감", "latency|지연|응답\\s*시간|sla", "AbortSignal|httpx\\.Timeout|readTimeout|callTimeout"]
slots: []
sources: []
sources_withheld: true
links: [measure-after-the-last-change, diagnose-from-what-ran]
---

# Keep latency targets separate from request timeouts

Rule. Measure the real call through completion. Record the full `elapsed_ms`
and enforce the approved latency SLA with `elapsed_ms <= target`. Never
hardcode that target as a client request timeout unless the owner explicitly
asks for a cutoff. Preserve independent transport and deadlock guards.

A 10 s cutoff turns improvements from 20 s to 14 s to 10.5 s into three
identical `TimeoutError` results. This right-censors the measurements.
All three runs fail the SLA, but the durations show which change helped.

For latest-wins interactions, cancel an in-flight request when a newer
input supersedes it. Check the request sequence and freshness on arrival.
Discard stale output while keeping the measured duration and SLA result.
