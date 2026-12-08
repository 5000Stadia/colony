# Running tests

Run tests in one command that ends when they do (or in the background, where your program itself wakes you at its
end: a colony wake is five minutes away at the soonest), their whole output in a file and a summary printed: pass or
fail, and which failed. On Codex a shell call returns within 30 s, so start it in an exec cell whose first line is
`// @exec: {"yield_time_ms": 3600000}` and that loops `r = await tools.write_stdin({session_id: r.session_id,
yield_time_ms: 300000})` until `r.exit_code` is set. Don't check on them while they run, and open the log only on a
failure, at the failing part. Each turn re-reads your whole conversation, so the turns around a test cost more than
the test (measured in November 2026: about a quarter of Codex's cost, most of it checking on running tests and
re-reading their logs).
