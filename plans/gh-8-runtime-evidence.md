# Issue 8 runtime routing evidence

Date: 2026-12-18

Claude Code 2.1.345 completed one bounded print-mode run using Haiku as the
main model and only the `Task` tool. It launched two subagents and both
completed successfully (`spawned: 2`, `completed: 2`, `failed: 0`). The saved
subagent transcripts recorded `claude-haiku-5-5` for the approved reporting
helper and `claude-sonnet-5-5` for the general development helper. Their
requested outputs were `REPORT_OK` and `DEV_OK`.

The session transcript is stored locally under Claude's project log directory;
the parent session ID is `725ef80c-8a85-4d96-a281-b065e923bcb1`. The route was
verified from each subagent transcript's model metadata. This is runtime
evidence, separate from the install status and unit tests.

Deployment read-back: the main model remains Haiku; `tokopt-route --status`
reports the Task/Agent hook installed and lists the route map. Tastytrade is
enabled in Claude's MCP configuration, `protect = ["tastytrade"]` remains in
tokopt policy, and `tokopt report` says `KEEP: protected`.
