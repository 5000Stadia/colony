# Running tests

Run independent checks together where faster. Use separate fixtures and ports. For suites that scale, set the
runner's worker count and request that many cores with `colony run --cpus N -- CMD`. The pool reserves capacity.
The runner starts the workers. Respect project limits and leave timing-sensitive checks enough room.

A run of about ten core-minutes or more goes to the cloud computers, private code included (rule u944f9b98), from either
program: `colony cloud run --tree PATH --setup FILE --pieces FILE --out DIR` in the background; it ends when every result
is in DIR. Quick tests, timing checks and what needs this computer's own programs, sign-ins or data stay here. Compare a
project's first cloud run with the same commit's run here, and explain each difference. Once that holds, a release may
rest on a cloud run, with the tests that stay here run here on the same commit (gate g76eb049e).
What differed the first time: files outside the tree or left out, old commits (`--history REV …` sends them, with
their authors' names and addresses), a path written in full, fonts (page heights, print, text read from a PDF), a newer Chrome, packages
expected in an offline cache. For a run a release rests on, `--setup` puts this computer's own versions there first: the
same Chrome, the fonts the pages use, any missing program. Compare by test id, not
only by count: a missing browser can skip a whole class in silence (`DIR/passed` keeps the last 1,000 characters of each
passing piece: end it with its summary and, where the runner doesn't name its tests, a digest of their list). Each run's sessions keep a copy of the code on claude.ai until the person deletes them there.

It's worth giving every project one whole run on a cloud computer left as it comes, installing only what the project's own
instructions name, and another before a release that changed pages, print or installing (those tests alone will do). A second
computer shows what leans on this one, and matching its fonts and versions hides that. Read each failure there as a
possible fault in the product before calling it the setup's: in one project, tests that passed here
and failed there led to printed totals running together, a phone page cut off and a record saved by the wrong button. It says
nothing about an iPhone or Windows.

Before trusting a new check, give it a case you know is good and one you know is bad, wrong in each direction that
matters. A check that can't fail looks like coverage: one speed check ran on sample books that held no orders, and one
data check refused readings that were too high and passed those 15 degrees too low. Comparing two files directly needs none.

When a touch test fails now and then, don't settle it by repeating it: record the time each event was made beside the
time the page handled it, and check what was saved. In one project that showed a swipe quietly moving a visit by 75
minutes, after twenty swipes that passed; in another, that only the test was at fault.

Keep a handle to each server or worker you start and stop that child in cleanup. If you must use a saved PID,
verify its start time and run directory against what you recorded at launch before signalling it. If ownership
is uncertain, leave it running and report it. Matching a name or command line with `pkill` or `killall` can
stop other projects' live processes.
A model under test, or a program a model wrote, runs where it can't see other processes: with `bwrap`, add
`--unshare-pid --die-with-parent`. A sandbox that hides only files lets one kill by name inside it end every project's work.

Run tests in one command that ends when they do (or in the background, where your program itself wakes you at its
end: a colony wake is five minutes away at the soonest), their whole output in a file and a summary printed: pass or
fail, and which failed. Don't check on them while they run, and open the log only on a failure, at the failing part.
Each turn re-reads your whole conversation, so the turns around a test cost more than the test (measured in November
2026: about a quarter of Codex's cost, most of it checking on running tests and re-reading their logs).

On Linux, Codex can lose a launcher to SIGTERM (exit 143) and kill the rest of its process group,
including a child shell recording the result. For a long, noninteractive test that should survive this,
run the recorder and test together in a separate session. Keep the caller waiting. This example takes
the full command, including `colony run --cpus N --`, in `"$@"`.

```sh
run_dir=$(mktemp -d) || exit 1
echo "$run_dir"
setsid --fork --wait sh -c '
    dir=$1
    shift
    echo "$$" > "$dir/session"
    "$@"
    rc=$?
    echo "$rc" > "$dir/exit.tmp" && mv "$dir/exit.tmp" "$dir/exit"
    exit "$rc"
' record "$run_dir" "$@" </dev/null > "$run_dir/log" 2>&1
rc=$?
tail -n 5 "$run_dir/log"
exit "$rc"
```

After 143, check `colony run --status`, the log, and the exit file before retrying. The separate session
can survive cancellation too. For an intentional stop, verify the recorded session still belongs to the
run and stop the test there. Never infer success from a missing result or repeat a release without checking
what actually finished.
