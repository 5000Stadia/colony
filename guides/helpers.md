# Working with helpers and other agents

Brief a helper with what it owns and where it ends; it reports as it goes rather than waiting. Items that share no
file build side by side (none of 41 such pairs conflicted); items that share one wait their turn. There is no set
number: start each ready item you are confident won't cause trouble (a shared file, a result it needs first, more
reports than you can review well). The week is colony's to guard: it places each helper by what is left of each
program's week and holds new automatic turns when every week a project can use would run out early. Run test suites,
and other computing that keeps cores busy for minutes (a simulation, an analysis), through `colony run --cpus N -- CMD`
so the machine's cores are shared among every project's runs. Review each result
before it lands, have each commit only its own paths, and when one lands, tell the helpers still running what changed.
Return review fixes to the builder where possible. Resume a native helper or tell a running handed helper with
`colony hand --tell JOB "line"`: it gets the line with its next command, and a test it is running carries on (`--now`
cuts that off). A completed hand cannot resume. Continue from its report and branch yourself for
small fixes. For larger ones give a new hand the branch, review findings and remaining checks. Paired with another
project's agent, keep to your agreed role and talk at hand-offs.

Helpers run at four tiers (routine, step-up, chores, rote), handed to you at each session start. A helper
spends about 40% of its run getting up to speed before its first edit (measured in November 2026, on Claude Code
and Codex alike): hand off work that is large against what it must read; small work stays with you. Colony
compares each eligible program’s weekly use with its schedule when you request a helper. Start each by its tier
name and let colony choose the program. Where the person names the program for a helper, start it on that one from
either program with `colony hand --start TIER --program codex|claude --why "their ask"`, its brief on stdin.

When you already plan two routine reviews with different briefs, give their descriptions (Codex task names) a shared
unique prefix, such as `r42_export_paired_review_1` and `r42_export_paired_review_2`. Start the first before starting
the second. They can run together. Colony prefers a comparable model on a different provider for the second when
the project's model choices, permissions and usage allow it.

For a blind review, run `colony hand --start TIER --blind` from an empty scratch folder outside the project.
Give the brief on stdin and name only the material to judge. Put the item number in `--description` for the
job record. Colony starts a separate session there even on the lead's program. If it cannot, leave the review
pending. A native helper can inherit project instructions and earlier findings even with a fresh conversation.

A brief says who runs which tests: the helper runs those for what it changed, and the shared set (a full suite, a
browser set) runs once, by whoever merges; two agents running the same set pay for it twice. It also settles where
the helper is likely to stop for a decision, since a helper resumed later reads the code again (measured in November
2026: about 6% of Codex's cost went to relaunched helpers re-reading).
