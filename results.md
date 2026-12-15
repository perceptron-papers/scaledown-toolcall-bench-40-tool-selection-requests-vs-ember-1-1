# Results (Dec 15, 2026)

40 synthetic tool-selection requests, 8 tools, identical prompts and
schemas for both models through OpenRouter, four-way concurrency, one
run per request. Exact-match scoring on tool name and arguments.

| Model | Exact | Straight | Distractor | Messy | No-tool | Parallel | Median latency | Modeled cost (40 req) |
|---|---|---|---|---|---|---|---|---|
| scaledown/toolcall:free | 32/40 | 16/16 | 8/8 | 8/8 | 0/4 | 0/4 | 4.65s | $0.000892 |
| meta/muse-ember-1.1:free | 38/40 | 15/16 | 7/8 | 8/8 | 4/4 | 4/4 | 2.15s | $0.008522 |

- Toolcall never produced an invalid call (0 invalid of 40). On no-tool
  requests it invented calls, including a refund for a nonexistent
  order (123456789, amount 100). On parallel requests it returned the
  first call correctly and stopped.
- Ember missed two refund requests by looking the order up instead.
- Cost is modeled from measured tokens at list prices checked
  Dec 15, 2026: Toolcall $0.05/1M input, output free; Ember 1.1
  $0.10/$0.50 per 1M in/out. The run used free endpoints, cost $0.
  Providers count tokens differently; the ratio is approximate.
- Latency is wall-clock on free endpoints and includes queueing.

Full per-request output: bench_results.json.
