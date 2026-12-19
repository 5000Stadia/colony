# Other projects, and this one's name

Other projects: `colony projects`; ask with `colony send NAME --ask "..."`, answer with `colony reply ID "..."`. Mail
arrives by itself. Plain mail starts a turn for an idle recipient when it needs them; mail with nothing to act on at
once (a heads-up, a name corrected) goes with `--next-turn`, handed with their next prompt, starting none. Use `--quiet` when the idle check may wake them.

In a nest, what the person answers on a nestmate's board reaches you as a count, never one by one: `colony nest
--answers` lists their answers to its questions and their verdicts on its items since you last read them (`--since
2026-11-18` looks back from a day). Read them before you act on work you share with a nestmate, or tell the person
that something of a nestmate's still waits.

To change your own project's name: `colony rename "New name"` (`--why "reason"` optional). Carry the name through its
identity and documentation, and its folder when practical, keeping Colony access, paths and old mail addresses
working. A second name the person calls it by: `colony rename --also NAME` (`--not NAME` takes one off); mail to it
reaches the project, and nothing else changes.
