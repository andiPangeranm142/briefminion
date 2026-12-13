# Draft issue: echo provider silently ignores `forced_tools`

Status: draft prepared locally from BriefMinion's building-block notes
(finding 3 in `docs/BUILDING_BLOCKS.md`). Not filed yet.

## Title

Echo provider silently ignores `forced_tools`; tool examples appear to
pass while no tool ever runs

## SDK version

openminion==0.1.22 (Python 3.12.3, Linux)

## Summary

Running a tool example against the echo provider returns only the echoed
prompt. The forced tool never executes, and nothing warns the builder.
The run exits cleanly, so a first tool example looks like it works while
no tool behaviour was exercised at all.

## Steps to reproduce

1. Configure an agent on the echo provider (the credential-free bring-up
   path).
2. Run the SDK's own `tool_agent.py` example, which forces the
   `lookup_order` tool.
3. Observe the output: the echoed prompt only, no tool result, no
   warning, exit code 0.

## Expected behavior

Either the forced tool executes, or the run warns clearly that the echo
provider cannot execute tools and a model provider is needed to test tool
calls. Failing fast with that message would also be reasonable.

## Actual behavior

`forced_tools` is silently ignored. Echo validates Agent wiring only,
not tool behaviour, but nothing in the output says so.

## Evidence from our runs

- The SDK's `tool_agent.py` example under echo returned only the echoed
  prompt; the forced `lookup_order` tool never ran and no warning was
  printed.
- In BriefMinion, `forced_tools` is load-bearing (research forces
  `search_news` first, compose forces `fetch_article`, save forces
  `save_brief`), so the echo path could not validate any of that wiring;
  we only discovered the gap by checking for tool output that never came.

## Impact

Echo is the path a new builder tries first, before any credential exists.
A silent no-op there costs a confusing half hour and can leave broken
tool wiring undetected until a real provider is configured.

## Suggested fix

Print a warning when a run requests tools under the echo provider, for
example: "echo provider cannot execute tools; configure a model provider
to test tool calls." Failing fast with the same message would work too.
