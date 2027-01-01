# Running tests

Run independent checks together, with separate fixtures and ports. For suites that scale, set the runner's worker
count and request that many cores with `colony run --cpus N -- CMD`. Respect project limits and leave timing-sensitive
checks enough room.

Where tests make a database by replaying every upgrade, keep a finished one and copy it. The tests this touched went
from 19 hours to 5½ in one project, from 207 seconds to 34 in another. A changed upgrade makes a new one by itself,
each copy gets its own secrets and ids, and one test compares it with one made the long way. If new customers wait for
the same replay, mend it in the product.

A run of about ten core-minutes or more goes to the cloud computers, private code included (rule u944f9b98):
`colony cloud run --tree PATH --setup FILE --pieces FILE --out DIR` in the background (`--help` gives the files'
forms); it ends when every result is in DIR. Quick tests, timing checks and what needs this computer's own programs,
sign-ins or data stay here. Compare a project's first cloud run with the same commit's here, and explain each
difference. Then a release may rest on a cloud run, with the tests that stay here run here on the same commit (gate
g76eb049e).

`--setup` installs the project, its test tools in the versions used here, and any package a test later expects
offline, all in its user's own folder: there is no sudo. Chrome is already in `/opt/pw-browsers`. Variables it sets
don't reach the pieces: each piece's command sets its own. `--user` takes a name no test uses, such as `cloudbox`.

What differs there. Read each failure first as a possible fault in the product: in one project they led to printed
totals running together and a record saved by the wrong button, in another to a restored copy that could reach
outside. Set a difference aside beforehand only for the run a release rests on.
- The clock is on UTC, where it may already be tomorrow (`TZ=…` in the pieces sets yours).
- A web proxy is set (`--no-proxy-server` keeps a test browser off it).
- Files outside the tree, and paths written in full, aren't there.
- Old commits come only with `--history REV …`, with their authors' names and addresses but no parents: a test of
  which commit is older stays here.
- Fonts (page heights and line breaks) and a newer Chrome. For a release, `--setup` puts in this computer's own.

Compare by test id, not only by count: a missing browser can skip a whole class in silence. `DIR` keeps only the end
of each piece's output (1,000 characters if it passed, 3,500 if it failed): end with the summary and, where the runner
names no tests, a digest of their list. Each run leaves a copy of the code on claude.ai until the person deletes it.

Give every project one whole run on a cloud computer left as it comes, installing only what its own instructions name,
and another before a release that changed pages, print or installing (those tests alone). It says nothing about an
iPhone or Windows.

Before trusting a new check, give it a case you know is good and one you know is bad, wrong in each direction that
matters. A check that can't fail looks like coverage: one refused readings too high and passed those 15 degrees too
low.

When a touch test fails now and then, don't settle it by repeating it: record when each event was made and when the
page handled it, and check what was saved. After twenty swipes that passed, one had quietly moved a visit by 75
minutes.

Keep a handle to each server or worker you start and stop it in cleanup. Before signalling a saved PID, verify its
start time and run directory against what you recorded at launch; if unsure, leave it running and report it. `pkill`
or `killall` by name can stop other projects' live processes.
A model under test, or a program a model wrote, runs where it can't see other processes: with `bwrap`, add
`--unshare-pid --die-with-parent`. A sandbox that hides only files lets one kill by name inside it end every project's
work.

Run tests in one command that ends when they do (or in the background, which wakes you at its end), their whole output
in a file and a summary printed. Don't check on them while they run (each turn re-reads your whole conversation), and
open the log only on a failure, at the failing part.

On Linux, Codex can lose a launcher to SIGTERM (exit 143) and kill its whole process group. A long, noninteractive
test survives this in a separate session, with the caller waiting; `"$@"` is the full command, including `colony run
--cpus N --`.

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

After 143, check `colony run --status`, the log, and the exit file before retrying. The separate session can survive
cancellation: to stop the test, stop that session, once verified as this run's. Never infer success from a missing
result or repeat a release without checking what finished.
