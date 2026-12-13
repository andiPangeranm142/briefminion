# Draft issue: default per-conversation token budget exhausts mid-research

Status: draft prepared locally from BriefMinion's building-block notes
(finding 16 in `docs/BUILDING_BLOCKS.md`). Not filed yet.

## Title

Default 100,000-token conversation budget is exhausted mid-workflow by the
SDK's own context packing

## SDK version

openminion==0.1.22 (Python 3.12.3, Linux)

## Summary

The default per-conversation budget (`max_total_llm_tokens=100_000` in
`_default_budgets`, `services/brain/constants.py`) cannot hold a
multi-turn tool workflow. The SDK's own per-request context packing
consumes most of it before the agent's work begins, and the run then
fails with an error that reads like a model problem.

## Steps to reproduce

1. Configure an agent with default budgets (no
   `OPENMINION_BRAIN_MAX_TOTAL_LLM_TOKENS` override).
2. Run a trivial smoke turn and watch the remaining budget.
3. Run a multi-turn tool workflow (in our case BriefMinion's research
   phase: forced `search_news`, then `fetch_article` calls in one
   session) and watch the budget across internal turns.

## Expected behavior

A default-configured agent can complete an ordinary multi-turn tool
workflow, or the failure clearly names the budget and the override that
raises it.

## Actual behavior

The budget drains through context packing alone, and the workflow fails
mid-task with:

> The task, messages and tool schemas exceed the remaining token budget.

Nothing in the error points at the env override that fixes it; we found
`OPENMINION_BRAIN_MAX_TOTAL_LLM_TOKENS` by reading SDK source.

## Evidence from our runs

- A smoke test that only said "SMOKE-OK" moved the budget from 100,000 to
  87,677, roughly 12k estimated tokens of packing for a trivial turn.
- Our first live research run burned the budget 100,000 to 48,388 to
  10,557 across a few internal turns, then failed with the error above
  before research completed.
- With `OPENMINION_BRAIN_MAX_TOTAL_LLM_TOKENS=1000000` set, the same
  workflow completes: the recorded live runs of 21 Nov and 10 Dec 2026
  both ran under that override.

## Impact

Every builder whose agent uses tools across turns hits this wall, and the
failure looks like a model or prompt error, so the debugging path leads
away from the actual cause. It is the single largest bring-up cost we
hit on the SDK.

## Suggested fix

Raise the default for tool-using agents, or scale it with the number of
tools and turns. Reduce the per-request packing cost if possible. At
minimum, surface the remaining budget and the
`OPENMINION_BRAIN_MAX_TOTAL_LLM_TOKENS` override in the turn error, so
builders find the fix without reading SDK source.
