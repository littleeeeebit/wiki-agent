# Reference — operating notes and audit commands

The Korean [README](../README.md) introduces the project to new readers. For
authoritative guides, see:

| Topic | Authority |
| --- | --- |
| Maintaining this program, pipelines, state ownership | [`docs/architecture.md`](architecture.md), [`docs/development.md`](development.md) |
| Installing and verifying hooks (Claude, Codex, global) | [`docs/hooks-setup.md`](hooks-setup.md), [`docs/chat-setup.md`](chat-setup.md) |
| Mobile companion and Android APK | [`docs/mobile.md`](mobile.md) |
| Jev maintenance, graph health, calibration, Langfuse | [`docs/jev-maintenance.md`](jev-maintenance.md) |
| Self-improvement experiments | [`docs/self-improvement.md`](self-improvement.md) |
| Shared rules and schema | [`index.md`](../index.md), [`SCHEMA.md`](../SCHEMA.md), [`ENFORCEMENT.md`](../ENFORCEMENT.md), [`MAINTENANCE.md`](../MAINTENANCE.md) |

Adapted for coding agents from Karpathy's
[LLM wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)
spec: raw sources are conversation and execution records, so ingestion counts
and compares rather than summarizing. `project` scope knowledge stays in the
target repository's `.wiki/` and `docs/` and never enters the hub.

## Layout

```
tool/        census · intersect · apply · inject · english_progress
             trigger_audit · lint · doc_lint · repo_lint · graph · repo_graph
  main/      the program's main: wiki query, worktrees, agents, review loop
  markers/   census markers, per language
operator/    shared rules that follow the person
craft/       shared rules that follow the technique
skills/      layer-3 procedures (after-merge, design-pass, retrospect, review-loop, write-markdown)
adapters/    per-project slot templates (real project adapters stay untracked)
raw/         census output and measurements (immutable, gitignored)
web/         the UI and wiki map; web/src-tauri/ is the desktop shell
```

## Census, graph, and trigger audit commands

```bash
python tool/census.py --project ~/PycharmProjects/<name> --out raw/census-<name>.jsonl
python tool/intersect.py raw/census-*.jsonl
python tool/graph.py --project ~/PycharmProjects/<name>
python tool/trigger_audit.py raw/census-*.jsonl
python tool/trigger_audit.py raw/census-<name>.jsonl --project ~/PycharmProjects/<name>
```

- `census` extracts four classes: repeated instruction, correction, resume
  demand, and partial completion, plus unmatched samples to prevent marker
  bias.
- Use the wildcard for shared rules only. Project knowledge stays unmeasured
  in that run. With `--project`, use the matching census file because
  `trigger_audit` measures every input against the selected project. Its
  subcommands (`replay`, `latency`, `usage`, `ab`) measure byte cost, hook
  latency, and weighted tokens per utterance (`input: 1, cache_write: 2,
  cache_read: 0.1, output: 5`).
- `graph.py` writes `graph.json` for `web/` (node size = injection size;
  colour = enforcement layer; dotted edge = co-injection frequency).

## Tracing and hub checks

- Set `LANGFUSE_BASE_URL`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` (and
  optional `LANGFUSE_TRACING_ENVIRONMENT`) in `.env` with `requirements-chat.txt`
  for Langfuse traces; missing keys or an unreachable server skip tracing
  without failing answers (`tool/main/tracing.py`).
- Run `lint --check` (hub rules, doc links, wiring drift, encoding, pipeline
  boundaries, `.cmd` ASCII, `laya/` isolation, `.omm/` shape) and
  `apply --check` for Claude and Codex (see [`docs/hooks-setup.md`](hooks-setup.md)).
- Public-copy withheld grounds (`sources_withheld: true`) are specified in
  [`SCHEMA.md`](../SCHEMA.md#grounds-in-the-public-copy) and
  [`docs/publishing.md`](publishing.md).
