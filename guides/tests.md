# Running tests

Run tests in one command that ends when they do (or in the background, where your program wakes you at its end),
their whole output in a file and a summary printed: pass or fail, and which failed. Don't check on them while they
run, and open the log only on a failure, at the failing part. Each turn re-reads your whole conversation, so the turns
around a test cost more than the test (measured in November 2026: about a quarter of Codex's cost, most of it
checking on running tests and re-reading their logs).
