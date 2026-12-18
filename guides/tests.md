# Running tests

Run tests in one command that ends when they do (or in the background, where your program itself wakes you at its
end: a colony wake is five minutes away at the soonest), their whole output in a file and a summary printed: pass or
fail, and which failed. Don't check on them while they run, and open the log only on a failure, at the failing part.
Each turn re-reads your whole conversation, so the turns around a test cost more than the test (measured in November
2026: about a quarter of Codex's cost, most of it checking on running tests and re-reading their logs).

On Linux a launcher can exit with 143 while its test continues. Before retrying, check `colony run --status`,
the run's log and its result. For a long test, save the exit code from inside a child shell in a fresh run
directory. Keep the outer shell waiting so an ordinary run still returns its status. For example, with the
test command and arguments in `"$@"`:

```sh
run_dir=$(mktemp -d) || exit 1
echo "$run_dir"
sh -c '
    dir=$1
    shift
    "$@"
    rc=$?
    echo "$rc" > "$dir/exit.tmp" && mv "$dir/exit.tmp" "$dir/exit"
    exit "$rc"
' record "$run_dir" "$@" > "$run_dir/log" 2>&1
rc=$?
tail -n 5 "$run_dir/log"
exit "$rc"
```

If the whole group stops, the result may be missing. Never infer success from a missing result or repeat a
release without checking what actually finished.
