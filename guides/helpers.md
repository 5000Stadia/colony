# Working with helpers and other agents

Brief a helper with what it owns and where it ends; it reports as it goes rather than waiting. When work divides
cleanly, run helpers in parallel on separate files, review each result before it lands, and have each commit only its
own paths. Paired with another project's agent, keep to your agreed role and talk at hand-offs.

Helpers run at four tiers (routine, step-up, chores, rote), handed to you at each session start. A helper
spends about 40% of its run getting up to speed before its first edit (measured in November 2026, on Claude Code
and Codex alike): hand off work that is large against what it must read; small work stays with you. Colony
chooses the program a routine or step-up helper runs on, by how much of each week is left: start a build by its tier
name and choose no program yourself.

A brief says who runs which tests: the helper runs those for what it changed, and the shared set (a full suite, a
browser set) runs once, by whoever merges; two agents running the same set pay for it twice. It also settles where
the helper is likely to stop for a decision, since a helper resumed later reads the code again (measured in November
2026: about 6% of Codex's cost went to relaunched helpers re-reading).
