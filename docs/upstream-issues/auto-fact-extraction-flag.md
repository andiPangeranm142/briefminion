# Draft issue: `auto_fact_extraction` flag does not stop the memory extractor

Status: draft prepared locally from BriefMinion's building-block notes
(finding 12 in `docs/BUILDING_BLOCKS.md`). Not filed yet.

## Title

`auto_fact_extraction: {enabled: false}` is parsed but does not stop the
`submit_output` memory extractor

## SDK version

openminion==0.1.22 (Python 3.12.3, Linux)

## Summary

Setting the documented opt-out in `agents.json`,

```json
"brain": { "auto_fact_extraction": { "enabled": false } }
```

is parsed by the config system into `module_configs.brain`, but the memory
extractor keeps running. Extra `submit_output` extractor turns still fire
during ordinary agent runs, each costing a model round trip.

## Steps to reproduce

1. Configure an agent with the top-level setting above in `agents.json`.
2. Run a multi-turn tool workflow (in our case BriefMinion's brief run:
   research, digest subagent, compose, approval-gated save) against any
   model provider, and count the model requests by turn type.
3. Observe `submit_output` memory-extractor turns in the request stream
   even though extraction is disabled in config.

## Expected behavior

With `auto_fact_extraction.enabled` set to `false`, no memory-extractor
turns run, and no model requests are spent on fact extraction.

## Actual behavior

Extractor turns keep running. The flag appears to be ignored, or to gate
something other than the extractor, which contradicts the workaround
builders are pointed at.

## Evidence from our runs

- Mock brief run, 20 Nov 2026 (echo/mock wiring): 12 of 23 model requests
  were `submit_output` extractor turns, with the flag disabled.
- Mock brief run against the scripted mock model, 20 Nov 2026: 16 of 31
  model requests were `submit_output` turns, including 4 memory-extractor
  turns the flag should have gated (the rest were freshness-classifier
  and task-revision turns).

## Impact

On a paced free tier, every extractor turn is a real model round trip:
quota, latency, and rate-limit exposure spent on a feature the builder
explicitly turned off. It also makes request counts hard to reason about
when budgeting a workflow.

## Suggested fix

Make the flag actually gate the extractor. If the flag is meant to gate
something else, rename or document it, and document the extractor's
per-run cost so builders can budget for it.
