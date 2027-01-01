# Colony roadmap

One board to follow and steer a person's long projects, each driven by its own agent, with colony keeping watch across them.


## Vision

**The aim.** From one board on phone or PC, the person steers many long projects whose agents build software
businesses can use and the person can earn from. Colony helps each project reach its own vision as efficiently
as possible. What one project learns should help the next succeed more often, reach higher quality or get there
with less time, fewer tokens and less of the person's attention. Colony keeps evolving as models improve.
It serves the person first while keeping open the possibility of serving others.

**The bar.** Even twice the speed never warrants lower quality. Aim for the best work frontier models can deliver.
Excel at deciding what to build and judging when it works well enough. Keep the board and machinery sound.
Judge the result against what a strong small studio would ship and maintain for the same brief, and autonomy
against the best published examples of agents working for weeks with little oversight.

**What must stay true** (ranked).
1. The bar.
2. Each project is its own. Colony provides the harness, stays out of the product and builds nothing for it.
3. Preserve the person's word. Decisions only they can make wait for their answer.
4. Preserve work through pauses and usage limits so it resumes where it stopped.
5. One board for every project, usable on phone or PC.

**How we'll know.**
1. Projects independently advance what their kind of product can do and reach real use in a business or earn income.
2. Each version is judged against what its users can now accomplish. A measure that improves while their
   experience worsens prompts a closer look.
3. On comparable later work, a reused lesson, tool or check improves the outcome or reduces the total effort
   at equal quality. Count setup, maintenance, coordination, repeat work and the person's interventions.

**Heading for now (Dec 19, 2026).** Deliver more of each project's promised result each day. Learn from real work,
check the benefit on the next suitable case and retire process that costs more than it returns.

## Working agreement

The next item (agreed Oct 3 and Dec 14): the agent chooses the next step on the vision's path and starts it, saying in
a few plain sentences what it is and why it comes next. Nothing waits for a yes, except what would change the vision,
drop a milestone or be costly to undo. This replaces the Oct 2 agreement to propose each item before building it.

Agreed 2026-10-02: keep this conversation and its pending-approval checks scoped to the shared Colony
project. Do not aggregate other projects' approvals or follow their approval acknowledgements here.
Bring another project's information in only for a specific Colony dependency or an explicit request.
Claude's paired review of Colony's work belongs to this shared project.

The person's words: "Additionally, mucking up your context with other projects approvals is not something
that should be a colony board behavior. I probably shouldn’t have. Had you concern yourself with any
updates on any other projects. Let’s just refocus here."

Agreed 2026-10-02: the primary Codex agent keeps its goal aimed at the next agreed pause and refreshes
it automatically when the next scope is authorised or a required check-in is cleared. The person should
not need to issue another `/goal`. Goal updates do not release unapproved work. This clarifies R71, rather than
adding an upcoming item.

The person's words: "Also codex goals should be encouraged to automatically be updated to the next
expected pause.  Im not sure if we specced that in upcoming or not".

Agreed 2026-10-02: completed items need no check by the person. Mark them done once the agent's own checks pass (tests, review); bring the person only nuanced judgements the next item depends on, or what needs their own eye (how it looks, feels or reads).

The person's words: "Consider it not necessary for me to check any specs unless there's nuanced judgments that need to be made before the next soec" … "Or my eye is important" … "These specs are mostly things we've discussed already".

## M1 — A harness that earns its shape

- [x] R1 Intention and blueprint, from the garden pilots' measurements
- [x] R2 The runtime
- [x] R3 Review only where the person declared risk
- [x] R4 Every part as a claim tested against a single agent
- [x] R5 The guide
- [x] R154 What the person hears: an item's shape, not each nail — done Nov 21: the reminder at an item's start, sent only where the person wasn't just talking with the project, raised the starts told in full from 15% (5 of 33) to 41% (9 of 22); Chat folds working notes with the work, and the person is shown about a quarter of the words per step. Starts in conversation stay at about 17%, by the person's choice (related: R144, R96, R140)
- [x] R24 When "the project is the memory" stops holding
- [x] R80 Un-pinned 2026-10-08 by the monitor on the person's word
- [x] R84 Projects free in their own folder by default
- [x] R86 Say how an item will be checked, and reopen what you produced before calling it done
- [x] R88 A vision aligned with the person's good, not only the task
- [x] R92 The vision's depth fits the project's scale
- [x] R26 A fresh reader for finished work about to leave the person's hands
- [x] R27 A non-code goal end to end
- [x] R29 Whether long-form work needs more than one agent
- [~] R184 Finished work sorted by default — agents finish what their own checks settle and bring the person the changes that need their judgment; live since Nov 22 (related: R86, R154); on hold: the Dec 6 reading found some routine checks still reaching the person
- [x] R185 Nestmates hear the person's answers — one count and one command to read. Checked in use across four projects on Dec 6 (related: R93, R148)

## M2 — The board: every project on one page

The optional Workspace layout in R178 puts every project on one swipeable row on phones. Both layouts use
the same Inbox, player and Usage readings. Classic remains the default during the trial.

The R314 phone trial opened a fixed build from Apps and the Inbox. A fresh reviewer switched
builds at 390 pixels and returned to the original at 320 pixels while development continued.
The first trial covers static files with classic scripts. Apps with their own servers remain outside it.

The R325 phone review found Connections on the first screen at both 320 and 390 pixels.
An independent reviewer reached Usage, saved a voice setting and followed a project link back to
the default intelligence slider. The person approved the revised layout on Dec 17.

- [x] R6 The board
- [x] R7 The colony protocol
- [x] R8 Mail between projects
- [x] R9 The phone console
- [x] R10 Add a project
- [x] R11 Waiting on you
- [x] R12 Providers
- [x] R97 Roadmap shapes that serve a project's shape
- [x] R98 The Library
- [x] R99 One board for the person
- [x] R100 Carry on by rule
- [x] R101 A weakened test is caught and owned
- [x] R119 HTTPS for the board and for projects' own servers, shared through Tailscale
- [x] R121 Colony comes back by itself after the machine restarts — the board survives a reboot with no one at the keyboard; confirmed on real reboots 2026-11-02 (related: R142, R120)
- [x] R120 After the drive upgrade, reassess memory and the machine's configuration — done on the new 2 TB drive and 40 GB; the memory at 3200, left untested by the person's choice (3400 failed the memory test) (related: R121)
- [x] R122 Timed wakes
- [x] R123 The player as the unheard line
- [x] R323 Make automatic reading of activity notices optional, initially off (related: R123, R275)
- [x] R324 Explore the Roadmap as a zoomable tree of work and dependencies (related: R319, R267)
- [x] R178 Switch between Classic and Workspace on one board and return to each project where it was left (related: R175, R310, R325)
- [x] R332 Give projects a recognizable picture from their first agent, editable in project Settings (related: R178, R127)
- [x] R333 Show one continuous wave through active project tabs in each project’s colour (related: R178, R332)
- [x] R334 Give the shared wave a soft white centre and a faster pulse behind helper icons (related: R333)
- [x] R335 Weave a few softly glowing trails through the active project strip (related: R333, R334)
- [x] R336 Weave three faster waves through the full height of working project tabs (related: R335)
- [x] R337 Draw the active project waves on every available display frame (related: R336)
- [x] R338 Restore the low project wave and broaden its glow with fine, flowing lines (related: R335, R337)
- [x] R339 Lower the shared wave and add two soft layers behind it (related: R338)
- [x] R340 Send energy pulses along the wave, light the lower half of working tabs, and anchor the wave to its tab
- [x] R342 Send fine electrical streaks through the existing waves and make the passing orbs smaller (related: R339, R340)
- [x] R343 Show only the two overlapping wave sets on working tabs, without orbs or electrical streaks (related: R340, R342)
- [x] R344 Halve the width of actual usage and even pace markers on the board and Usage page (related: R177, R310)
- [x] R348 Keep the project breakdown on the main usage bars and simplify only the Throttle card (related: R344, R177)
- [x] R345 Vary the transparency of the stronger lower waves and keep the fine upper lines steady (related: R343)
- [x] R329 Keep quiet projects reachable beside the latest activity in the Workspace phone header (related: R178, R135)
- [x] R314 Open the same private static build from Apps and the Inbox while development continues (related: R170, R226, R74)
- [ ] R367 Each project's working app in Apps, saying which build it is and how old, so feedback is about the right version. Discussed Dec 17. On hold: the person said not now (g50b55f67, Dec 24); waits for their word (related: R314, R175, R181)
- [x] R325 Group Settings for easier scanning and tapping on phones, with Connections near the top (related: R178, R321, R310)
- [x] R124 The steward goes by the name the person gives it
- [x] R133 History plays onward
- [x] R204 History reaches back across every project
- [x] R134 Pause a project, and resume it
- [x] R135 The project band
- [x] R136 Active states drawn apart, helpers as dots, and the band ordered by them
- [x] R142 Idle sessions hibernate
- [x] R145 Send is type and Enter
- [x] R150 Status reports
- [x] R151 Playback steps part by part
- [x] R174 A bar of colony's over every app in development: point at a thing, say what to change, and its agent gets both; the page play button rides in it — the person adopted it Nov 19, for their eyes alone, never on a finished product (related: R173, R175)
- [x] R175 The phone's thumb button: one round button for what is wanted at hand, and an Apps sheet of every project's live addresses — the person adopted it Nov 19 (related: R174, R170)
- [x] R176 Context used under each reply, where it costs nothing — the person's yes on conditions, Nov 19
- [x] R180 A message its console doesn't take waits in Chat with why, and goes in by itself in order; a draft left at the console goes first — the person's idea, Nov 20 (related: R145, R31)
- [x] R181 Each app a project serves has a name of its own, which the person may change in the Apps sheet for their eyes — the person's ask, Nov 20 (related: R175)
- [x] R91 Closing a project safely
- [x] R94 The board from anywhere, safely, through Tailscale
- [x] R95 The board, phone first, from a review of the person's own board
- [x] R96 Chat beside each console, and a board that keeps up with the person's day
- [x] R108 A floating player for reading aloud, over every page of the board
- [x] R109 Tokens spent, on colony's Overview
- [x] R110 The player reads every project in turn, each named, each in its own voice
- [x] R112 A message box over every page, tied to a project
- [x] R200 The board judged as the person's end of the harness, and what each project is on at a glance
- [x] R216 Working on right now at the top of each roadmap (related: R200, R19)
- [x] R217 Roadmap references by title on screen and aloud (related: R216, R164, R173)
- [x] R218 Visual reports in HTML, easy to read on a phone and find again (related: R126, R140)
- [x] R219 Skip to the next agent reply in one tap (related: R123, R151)
- [x] R220 Show which consoles have picked up the saved default intelligence (related: R69)
- [x] R221 Preview the intelligence and cost selected by the balance slider (related: R69, R220)
- [x] R330 Explore how Auto chooses a model for each tier on Usage (related: R221, R310)
- [x] R222 Estimate slider costs from the last 100 agent turns (related: R221, R191)
- [x] R224 Compare estimated costs using each provider's last 100 turns (related: R222)
- [x] R208 The Inbox's three kinds told apart at a glance, each its own icon and colour
- [x] R358 Keep the message being answered in view: ↩ in Chat holds it just above the box until the page is scrolled (related: R219, R308)
- [x] R359 Head every Inbox card from a project with its picture and name, on a wash of its colour (related: R332, R208, R254)
- [x] R360 Hide an Inbox card for some hours, or until a time of day, as well as until a day (related: R160)
- [x] R361 Auto pauses after three hours without a touch on the board, so replies nobody hears stay unheard (g497a661c)
- [x] R362 Summaries play before the rest of the line, one after another in the order asked; one asked for while another is written or read comes after it, and none is lost to the next, a pause or a reload (the person's direction, Dec 22) (related: R255)
- [x] R363 Coming back to a waiting line: after half an hour of Auto not reading, with five or more replies waiting, the tap that resumes it offers a summary and then on, all of them, or only what is new (the person's direction, Dec 22) (related: R255, R361, R362)
- [x] R368 Choose which projects a summary covers: the rest are read one by one after it, and the choice is kept for next time (the person's request, Dec 24) (related: R255, R362, R363, R275)
- [x] R369 Workspace is the layout everyone starts with, Usage keeps the board's header and buttons, and each program's week is charted against its even pace (the person's yes, gc1cd398e) (related: R178, R310, R177)
- [x] R374 A working note left open in Chat says it is one, and Auto can read those too, off to start (the person's request, Dec 26) (related: R154, R275, R123)
- [x] R375 A project that keeps a clipboard has it among its views: in More on a phone, among the tabs on a computer (the person's request, Dec 26) (related: R259, R369)
- [x] R376 Undo on an answer or an Approve, for a few minutes, where it was tapped: two were tapped by mistake in three days (meec9f5ad) (related: R212)
- [x] R377 An item on a clipboard can be flagged as needing the person: it becomes a card in their Inbox, and the card opens that item on the clipboard (the person's design, Dec 26, gc470399c) (related: R375, R170)
- [~] R378 A draft behind a clipboard item can be changed or commented on where it is read, on hold: live Dec 26 on one real item, the person's own use of it decides whether it spreads (the person's yes, Dec 26, g92095609) (related: R377, R126)
- [x] R379 One Workspace for each project: Clipboard and Library behind one button, one Archive for both, what is new to see in the Inbox, and the person's direction on each item carried through a compaction (the person's go, Dec 26, ge6b6de9b); started Dec 26 (related: R377, R378, R272, R260)
- [x] R380 One safe place in Colony for each project's temporary work, with each project saying weekly which old copies can go, and the computer restarted each week in a gap that cuts no run off (the person's asks, Dec 27) (related: R210, R121)
- [x] R381 The marks on projects' tiles wear the colour of the program each main agent runs on, seen at a glance (the person's request, Dec 27) (related: R251, R276)
- [x] R382 Four habits from outside, fitted to Colony: protection built only against dangers that were named or seen, one small upkeep job when a week has room to spare, a measured time for each milestone's most used action, and work too hard for today's models tried again when a stronger one joins (approved g6459ac1c, Dec 28)
- [x] R370 What only one program can do, kept as a short list with each program: agents are told what the other can do that theirs can't, a helper can be started by such a need, and a new model's arrival asks for the list to be checked (the person's direction, Dec 24) (related: R266, R294)
- [x] R356 Download a file from the Library, Overview or document reader (related: R272, R265)
- [x] R355 Announce new models on the intelligence graph in From colony and leave pacing on the board (related: R266, R306, R330)
- [x] R331 Split temporary disk space from each project’s files on the computer card (related: R209, R310, R311)
- [x] R209 This computer at a glance: CPU, memory and disk, each split by project, colony itself, everything else and free, live
- [x] R212 Replies taken out of the read-aloud line, one or a run of earlier ones — with twenty waiting they often want only the newest few, and the line has only Clear for all of it; the person's ask, Nov 30

## M3 — The monitor: acting for the person

- [x] R13 The monitor and its watcher
- [x] R14 The helm, project by project, with a standing direction
- [x] R15 Supports
- [x] R16 Scouting
- [x] R17 A console survives a memory kill and comes back to its conversation
- [x] R152 Tell projects, then the steward retired
- [x] R82 Active hours
- [x] R87 A frozen console is restarted by itself
- [x] R90 A quieter monitor
- [x] R93 Nests and the steward
- [x] R111 Digests for the steward
- [x] R210 A daily maintenance check, no model
- [x] R223 Chat holds messages through the credit stop and exhausted usage windows, then delivers them in order (rest: R312)
- [~] R312 One reply or one small approved task during safe pause — on hold: needs a provider-enforced subscription-only launch (related: R223, R134, R183)

## M4 — Colony on its own board

- [x] R18 Colony as a project on its own board
- [x] R19 The roadmap brought on board
- [x] R20 The watcher reports what is true
- [x] R21 Message
- [x] R30 Finished milestones load folded, and those before the first unfinished one fold into Completed
- [x] R31 Nothing is typed onto what the person has half-typed in a console
- [x] R32 The roadmap folds and orders itself by the work
- [x] R33 Not yet takes an item off the person's list until the agent says it's ready again
- [x] R34 The overview line reads Roadmap
- [x] R71 One switchable primary and canonical Vision/roadmap for a shared project, inherited item owners wit…
- [x] R74 Fix and simplify R71 and continuation from the 2026-10-02 review
- [x] R75 Research reads, never acts
- [x] R76 Questions that wait for their moment
- [x] R77 Every record of the person's words carries the agent's reading
- [x] R78 Guidance as principles, mechanics as exact commands

## M5 — Public: anyone can start with it

- [x] R35 Ready to publish
- [x] R102 A colony showcase
- [x] R125 A fresh install reaches a working board
- [x] R126 Overview, Roadmap, Library and Showcase
- [x] R128 Pictures, PDFs and tables in Chat open full screen
- [x] R129 What the person asked colony-codex directly during Claude's pause
- [x] R127 Migrate and go
- [x] R165 Backup built in: where colony keeps a nightly copy of itself is a setting, and colony makes the copy
- [x] R166 Setup without an interview: what a new board's person still has to choose stays on the front page until set or skipped, and colony offers what it can find out itself (their answer to gate g83cf4403; related: R125, R165, R152)
- [x] R167 Active hours removed: nothing is held by the clock; the Inbox carries what needs the person at any hour (their decision, gate gc82fee43; undoes R82)
- [x] R168 Week limits for the whole colony, per program, with a project's own in its place: past a program's limit no project starts new work on that program, and each carries on with the other (their answers to gates gfb778909 and gca2f5233)
- [x] R89 The showcase

## M7 — Codex as a full option: from install to a project's agent

- [x] R36 A project's console runs on Codex
- [x] R37 Two projects can share one folder
- [x] R38 A new console's start-up questions
- [x] R39 Delivery for Codex through its own hooks
- [x] R40 Model and effort guidance for Codex, researched and marked claimed or measured, with the Codex entr…
- [x] R41 Colony starts with either program installed
- [x] R42 Each provider knows its program
- [x] R43 Claude-only extras
- [x] R44 The monitor runs on whichever program is installed, its brief where that program reads it
- [x] R50 Settings
- [x] R62 Agent programs kept current
- [x] R63 Usage limits watched
- [x] R113 Work behind a turn shows and is minded on both programs
- [x] R114 A Codex consult starts clean, as Claude Code's does
- [x] R115 The person's standing rules have one home for every seat and program, kept with their words, why an…
- [x] R116 Provider shapes, from one source
- [x] R117 Codex's missing analogues from the audit
- [x] R85 Codex keeps app access across its own updates

## M8 — Models chosen from evidence

- [x] R45 Benchmark records and a card per model and effort level
- [x] R46 Today's lineup researched and recorded, once
- [x] R47 A Models page on the board
- [x] R48 Each project's model plan
- [x] R49 Adding a model to colony includes its research check
- [x] R51 Each connected program's models are discovered
- [x] R52 Artificial Analysis as the single source
- [x] R53 Settings
- [x] R54 First-time setup
- [x] R55 Choosing models
- [x] R61 Three tiers from one early, general score
- [x] R64 Every role chosen by the data unless the person picks
- [x] R65 Effort by role
- [x] R66 Codex consoles reachable from the ChatGPT app, as Claude Code's are through Remote Control
- [x] R67 Vision, path and next step


- [x] R68 Rolling fresh context

- [x] R69 Choose model-and-effort pairs by an intelligence goal first

- [x] R72 Auto keeps consultants and the step-up helper at the shared Intelligence Index ceiling at all seven…
- [x] R73 Restoration skips repeating a carry-over whose ID is already present in the native compaction summa…
- [x] R153 Model data from Artificial Analysis's new free list: only the models colony weighs, no page reading
- [x] R81 Turbo
- [x] R83 Turbo's end returns each project to its usual posture
- [x] R169 Two subscriptions as one pool
- [x] R182 Each week used to the full by its reset — the person closed the automatic-push trial as built on December 4 (related: R169, R81)
- [x] R357 Plan expiring weekly resets by provider and keep pacing in step with confirmed refills (related: R182, R328)
- [x] R364 Lean the helpers toward one program by hand, and plan around the resets held: one switch on Usage (a program, Auto, the other) that ends by itself when that week turns over, resets entered with their expiry, and a short message at each weekly reset saying whether that week should use one — the person's direction, Dec 22 (related: R328, R357, R189)
- [x] R327 Check once for overlooked approved work when Turbo finds an empty queue in the final day of a provider week (related: R182, R227, R307)
- [x] R328 Use expiring capacity first across comparable helper tiers while project leads stay in place (related: R183, R256, R287)
- [x] R350 Start new projects with the highest scoring eligible lead across programs, keeping explicit choices and helper pacing (related: R288, R341, R189)
- [x] R352 Reconsider the route to the vision at a milestone after a substantial lead model advance (related: R350, R244, R320)
- [x] R351 Make remote app access opt-in and keep pairing out of agent startup (related: R66, R302)
- [x] R341 Balance new helpers across eligible providers by the gap between actual and expected weekly use (related: R183, R189, R328)
- [x] R183 New work placed on the program with more room
- [x] R202 A Codex-led project's helpers can go to Claude
- [x] R203 Claude's cache priced as it is written and read
- [~] R189 One project, one agent, any program — a project's own agent runs on whichever program the pool picks by intelligence, cost and each week, switching only at a week spent, where the move pays, never back and forth (switches made tactical at the person's direction, Nov 25); one card, Inbox and mailbox per project, the per-program copies merged back; the agent uses other families on purpose for contrast; the person's idea, Nov 24, approved: build it, trialled on one project first; begun Nov 24 at the person's ask: copies fold back (colony lead --fold), all of them once Codex's week is reset, the pool's choice at each refresh dropped Nov 25 at the person's direction; built Nov 25 at the person's ask: a week that holds a project moves its agent to a program with room instead of halting it (one project moved that evening) (related: R169, R183); widened Dec 17 at the person's direction: a lead also moves when its program is held back and the other has room it would lose, staged to land at a good time (at a refresh, never mid-build or mid-conversation; a list of bad times kept), at most once a week per lead so it never flips back and forth, one lead at a time: once Throttle's hold on a program passes a threshold and the gap persists, the lead whose last four hours did most to cause it moves, and the next candidate is weighed four hours later only if the gap still holds (the person's design, the same day), with a handoff package that sets the agent up on the other program; colony's own lead first, once the builds under way land; Dec 20, built a one-time main-agent handoff in project Settings; on hold: the first move the pace design makes by itself
- [x] R190 Past a limit on credits, the person's setting: stop (the default) or use them; and every pause keeps the work: a build paused in its own conversation and carried on at the reset, an agent told mid-turn to stop at a safe point, a turn still at work at the limit stopped with its conversation kept; the person's ask, Nov 24 (related: R169, R182)
- [x] R191 Each job's cost and outcome on record (related: R169, R183, R192)
- [x] R192 A trial of risk tags, followed by one-turn step-up (related: R191, R169)
- [x] R225 Prefer different providers for two planned review passes (related: R169, R183, R192)
- [x] R193 A conversation refreshed before its quiet outlasts the cache — a Claude lead at 120k tokens or more, quiet 50 minutes, is refreshed while its one-hour cache still holds it, so the wake that ends the quiet writes back a small conversation; a third of one project's cost, simulated on a week; the person's ask, Nov 25; read Nov 28: a wake after a quiet writes about half; leads waiting on helpers now reached too (related: R144, R191)
- [x] R194 Each project's own notes on how models do — where a helper's work plainly shows its model strong or weak at a kind of task, the agent says so in a line on the job's outcome; colony keys it to the model and hands the notes back beside the tiers at each session start, so a choice isn't repeated blind; the person's idea, Nov 25; read Dec 9 (519 notes written, none seen used) and taken back with the person's yes (gate g0510370f): a note is kept with its job, no longer asked for or handed back at session start (related: R191, R192)
- [x] R195 One answer to whether a project is busy — what runs for it now (its console mid-turn, helpers on screen and on the other program, background commands, items in flight), kept in one place and read by every notice that depends on it: the idle nudge, the leftovers notice, carry-on, the board's label, the restart's wait; five notices got it wrong over Nov 23-24, each found by a project's report; the person's yes, Nov 25 (gate g3b444e50), with the improvement shown, not only tests passing; built Nov 26; live reading Dec 10: no idle nudge or turbo note while a helper worked (0 of 58 and 0 of 2, against 5 of 15 nudges before) and no wrong-state report in 50 dev reports (five in two days before) (related: R183, R189)
- [x] R196 A lead switches between items, by the week: back to the program chosen once its week has room, off a week ahead of running out; finished items show their use
- [x] R197 The roadmap toward the vision carries on past an approved version — an approval no longer ends the work by default: the lead plans and starts its next version from the approved work, and stops only where the person pauses it, at what is theirs to decide, at a usage pause, or when no approved work is left (then it asks them what comes next)
- [x] R198 A version the agent's own checks settled carries on without a sign-off — a version with no item at [?] is accepted on its checks when presented, and the roadmap carries on (R197); one holding an item at [?], or sent back by the person, still waits on them; a project idled overnight on a working feature's sign-off, the person's question, Nov 26 (roadmap/R198.md) (related: R197)
- [x] R199 Every card that waits on the person ends in the one question it needs them for — a decision, a question in the console, a version to review and a try each carry one sentence ending in a question mark, a yes or no where it can be, else the choice and what decides it; the card is the brief and that question its last line; the person's direction, Nov 26 (roadmap/R199.md) (related: R186, R198)
- [x] R201 A version waiting on the person's review lets the next one start meanwhile — starting the next sets the review aside, its card, receipt and answers as they were; newer work built on top no longer takes it off the Inbox (a changed file shown, or an item reopened, still does); an approval lets the version under way carry on, and corrections asked of one set aside start once that one is presented. The person's yes, Nov 27. (roadmap/R201.md) (related: R197, R198, R199)
- [x] R205 A helper's conversation kept to a useful size
- [~] R206 An item's running notes, shared by every helper on it — the Dec 2 reading confirmed that helpers use the notes and leads carry selected points at close. On hold while the notes exceed their one-minute reading target (related: R205)
- [x] R207 Quiet mail between agents: a low-priority note waits for the next turn

## M9 — Consulting at decisions costly to change: the most insight per dollar

Result (Dec 14): the strongest model reads each project's plan as its milestones close (the architect), and
consultants answer at decisions costly to change; Dec 7–13 the two cost about $738 at API prices across seven
projects. The most insight per dollar is not yet shown: the strongest seat's edge waits on ten fair pairs, and its
advice is now judged by what survives the next version (R215).

- [x] R56 The consult call for each program
- [x] R57 colony consult
- [x] R58 Gates carry the consultants' points, each accepted or rejected by the person
- [x] R59 The rule in every project's instructions, with examples of costly decisions
- [x] R211 The architect: the strongest model reads a plan before it is built, and a phase once it is — every way the strongest model comes in today is the lead's own call, and a lab cannot see its costliest misses; the person's idea, Nov 30: by finished items with substance, never the calendar, and none for a plain task list; built and live Nov 30; the two-week verdict, Dec 14: every moment kept, the plan reading on the strongest seat for now (its blind test turned out unfair; settled Dec 23 by 13 fair pairs, R215.md), its cost cut by spacing and the seat's move (R215.md) (related: R192, R169)
- [x] R213 The strongest model at chosen moments only
- [x] R214 With its next turn: a low-priority choice for the person's messages and their Needs you answers — it waits for the agent's next turn of any kind instead of starting one; replaces R213's hold for the strongest; the person's ask, Nov 30 (related: R213)
- [x] R215 The strongest model by money at stake — one plan reading when what a project spent since its last reading passes a level, in place of the architect's count rules and clock; a look at the two items it names before they are built; trouble widened; two brakes; every third reading also on the workhorse until Dec 23, when 13 fair pairs judged blind twice kept the plan reading on the strongest model (R215.md); the person's yes to the proposal, Nov 30 (related: R211, R213, R214)

## M10 — Connections: outside services every project can use, safely

A project can ask for a service and the person can see what access it would get. Check it from the request
through From colony, including a read scoped to one project and a write that only runs on its own approval.

- [x] R103 One colony element through which projects reach outside services
- [x] R309 Service requests from projects and Connections, setup results in From colony, and named local accounts by project (rest: R321, R322) (related: R103, R179)

Result, Dec 17. The independent phone check passed with stand-ins for Linear and Google Calendar.
Both respected project scope, required approval for each write and returned changed tools to review.
Live hosted requests check setup only. R179 covers the conditions for enabling real access.

- [x] R317 Show which account an approval will use and warn on the card if it changes, so the person can see what a tap would do (related: R103, R309, R160)
- [ ] R326 Compare NightSkill with a direct browser lookup on two disposable accounts. On hold: trial planned, execution awaits approval (related: R309, R321, R322)

## M11 — Wiser colony: what one project learns, the next one starts with

The person, 2026-10-25, asked: "How do you propose we can improve the wiser per project evolution? Would we have shared lessons for like actions? Would we have a research department subagents that were doing research would reference in conjunction with ?" To the proposal (gate g6e6733): "Add it, start with lessons and the research library". Agent's reading: a lesson is worth most at the moment of the action it is about, the way the hold rule rides in each connection, not in a document read once. Lessons come from evidence colony already keeps (declines, ratings, gate answers, redone work), counted by the steward, and the person adopts each with a tap. Research done once is kept for every project, with a date to look again. No standing research agents. Nov 26: agents adopt their own lessons, and the person can retire any (R200).
Measure: adopted lessons the mistake came back despite · count: colony lesson --recurred
- [x] R104 Lessons tied to the action they're for
- [x] R105 A shared research library
- [x] R106 Standing rules that survive compaction
- [x] R107 The board checks ready work
- [x] R131 Q Branch, colony's research department (removed by R159)
- [x] R146 Knowing whether colony's changes helped — a warning system read from what colony already records: outcomes, friction and cost kept apart, labels with evidence, a frozen ruler, exposure marked; shaped with colony-codex; builds after Friday's reset (related: R131, R144)
- [x] R147 Research in a locked room — one standard way any agent or helper researches the open web: prompt in, text out, a profile per provider, an OS sandbox that sees only its workspace, every call logged, output screened before an agent with tools reads it; Q Branch its first user; builds after Friday's reset (related: R75, R131)
- [x] R148 Dev mode: projects report where colony's shape gets in their way
- [x] R347 Dev mode idea tickets for improvements that can benefit another project (related: R148, R146, R105)
- [x] R171 History kept by section, with a one-line ledger (related: R144, R146)
- [x] R187 A finished item asks what came to light late — one sentence at an item's end: where something surfaced late, by luck or through someone else, and a few minutes' change to how the work is checked would have shown it at once, the change is made then; a tidying look weighed against it; the person's idea, Nov 23, shaped by a project's answer; trial read Dec 7: kept (two gaps closed in live use, no cost seen) (related: R139, R184)

- [x] R137 Waiting costs nothing
- [x] R138 A helper never wakes its lead just to say it is still waiting
- [x] R139 When a cleanup pass pays — the per-project check; its first pass (the roadmap) measured: paid back in about 2.75 weeks
- [x] R144 Topics closed as they end
- [x] R143 A small roadmap
- [x] R132 A bar for a creative item, picked by the person from real examples
- [x] R140 Guidance arrives at its moment
- [x] R141 Questions in flight only for the unforeseen

## M12 — After the audit: friction on record, and the Inbox

- [x] R156 An audit of colony as a whole: what makes it effective, what gets in the way, and whether any part should be built differently. A short report, not a plan — the core is sound and well used (plain files, lasting consoles, one seam between programs, decisions with defaults, mail, the plan); what weighs on it is one file doing three jobs, instructions said in several places, and adding faster than checking what pays. Proposed, not built: split the big file, a pass of subtraction on the texts, count before building and once after (related: R131, R154)
- [x] R157 A commit chained to a piped test run is turned back
- [x] R158 `colony friction`: the friction on record in one list, run on demand, for a reading across reports — no model run, no words in any agent's context, nothing runs it by itself (related: R146, R148)
- [x] R159 The research flag on the library; the research department removed
- [x] R160 The Inbox: what needs the person, one item at a time, in an order that is built in; and no choice made by omission
- [x] R161 The page follows the voice by a switch the person sets, in place of rules that guessed when to: on, it goes to what is being read from anywhere; off, the page is never moved; leaving that chat by hand turns it off
- [x] R162 A link to a project's site is looked at when it is tapped: up, the person is sent on; down, colony starts it with the command the project gave, with no agent; what cannot open is said to them on a page
- [x] R163 A message to one project can be copied to others, or sent to a whole nest: Cc beside To in the message box, and each nest with two or more projects on the board as a row in the To list; every copy's first line says who else has the same words, so no agent passes them on; several ticked in Tell projects carry the same line (related: R152, R112, R93)
- [x] R164 Each Inbox card can be read aloud: a play button on the card sends its words to the board's player, in the project's own voice; a second tap holds it, and the Inbox stays where it is
- [x] R170 One link to open on every card waiting on the person — the link its agent gave, else the address or board entry its words name, else the project's live address; the project's Library is its link board, its live addresses there by themselves; a deeper page asked for in the reply of `colony ready` and `colony gate`, never as a standing rule (related: R160, R162)
- [x] R172 Flip through the Inbox: back and forward, or straight to a card by its number
- [x] R173 A play button on every project page: one tap reads the page in the project's voice (related: R164, R172)
- [x] R186 A decision's card is its own one-page report: the situation, each option for and against, and the agent's recommendation
- [x] R188 The Inbox in two: Needs you apart from Ready to try
- [x] R226 A try card the person can use from their phone — the guidance agents follow to write a try card, rewritten from the 15 of 42 send-backs (Nov 10 – Dec 5) that were about reaching the try rather than the work: a dead or stale link, no way in, sign-in off, the thing not findable from where the link lands; in place of a second walk before sending, by the person's direction (Dec 6); a blind test tied with today's wording (10 of 10 each), so it is judged on live cards; the week's verdict, Dec 14 (.board/kept/weekly/verdict-2026-12-14.html): kept: the address check refused one card whose link opened only on this machine, and nothing that would have opened; a Not yet on 1 of 33 try cards sent, against 6 of 44 the week Nov 29 – Dec 5 (each card sent counts once, so a try sent twice counts twice) (related: R170, R186)
- [x] R227 A question or try waiting on the person holds only its own item — carry-on and turbo wake the project for its other approved work; most of about 300 idle hours (Nov 15 – Dec 5) sat behind one wait on the person; the person's yes, Dec 6 (gate g2762bfc6); the week's verdict, Dec 14 (.board/kept/weekly/verdict-2026-12-14.html): too little to tell, so it stays: no project sat idle beside a wait while approved work was free, with no before measured the same way (related: R195, R184)
- [x] R228 Parallel by territory, and fewer tokens per item — briefs name the files their item owns and its check; items with no shared files are built side by side, those that share one queued; a landing is told to the helpers still running; a helper's fixes go back to it; the person's yes, Dec 6 (gate g2762bfc6); the week's verdict, Dec 14 (.board/kept/weekly/verdict-2026-12-14.html): the brief wording on naming files taken out, the person's yes (ask a8014bd8a): helpers reached their first edit sooner (a median 9 steps, against 14.5) but just as much without it; building side by side stays (Bookflow finished 27 items against 19), with landings told and fixes back to the same helper (related: R191, R205)
- [x] R229 Each project's hot spots, sent to it — the few shared files behind most merge conflicts, as findings for each project to take out in its own code; the person's yes, Dec 6 (gate g2762bfc6); the week's verdict, Dec 14 (.board/kept/weekly/verdict-2026-12-14.html): taken out, the person's yes (ask a8014bd8a): no more such findings are sent; neither project took one out, and conflicts rose from 53 to 87 (related: R234)
- [x] R230 Why Codex lead conversations run long past their 150,000-token reminder — 12% of Codex's spending; the cause found and colony's part fixed; the person's yes, Dec 6 (gate g2762bfc6); the week's verdict, Dec 14 (.board/kept/weekly/verdict-2026-12-14.html): kept: Codex lead calls past colony's refresh size fell from 39% to 3%, on two small projects, as the business projects led on Claude (related: R205, R193)
- [x] R231 Codex waits out a test in one call — on Codex, agents check a test still running instead of waiting for it: 3,391 such checks in two weeks on two business projects, about a fifth of their tokens; the testing guide now gives the one exec cell that waits the whole run (tried live: 0 checks, against 2 without it; a new command for it added nothing and stays out); the person's yes, Dec 6 (gate g5b6a20ec); the week's verdict, Dec 14 (.board/kept/weekly/verdict-2026-12-14.html): taken out, the person's yes (ask a8014bd8a), with the program fact read each night for it: checks on a test still running rose from 4.1 to 6.9 per Codex test run, on thin evidence as the business projects led on Claude (related: R228, R230)
- [x] R232 A hold on the person reaches their list — colony tells an agent when an item of its plan waits on the person with nothing of it on their list; one question sat 27 days in a plan before reaching them, one project's five holds about 4 days; the person's yes, Dec 6; the week's verdict, Dec 14 (.board/kept/weekly/verdict-2026-12-14.html): too little to tell, so it stays: it never fired, and costs nothing while quiet (related: R227)
- [x] R233 Splitting partly delivered work is optional again. Two weekly readings showed no clear benefit from requiring a split. The hold marker still shows what waits (Dec 21, g1d3258ea, related: R227)
- [x] R234 Each project's test findings, sent to it — a 68-minute merge check run 66 times in two weeks, browser tests run one at a time (colony's own test split dropped: it would save 2 seconds at most); the person's yes, Dec 6; the week's verdict, Dec 14 (.board/kept/weekly/verdict-2026-12-14.html): kept: Bookflow took up its merge-check finding, and its merge check's median fell from 75 to 39 minutes (related: R229, R231)
- [x] R235 Decision pages — a decision that turns on something to see or on figures links a short page made for it, its link checked like a try card's; 36 of 48 decision cards linked nothing; the person's idea and yes, Dec 6; the week's verdict, Dec 14 (.board/kept/weekly/verdict-2026-12-14.html): kept: 14 of 77 decision cards linked a page made for them, against 3 of 25 (related: R186, R226)
- [x] R236 What colony itself spends, element by element — every part of colony that costs tokens (its words in each agent's context, the turns it starts, its own model runs, the work its guidance asks for), what each spent, and how far its benefit is shown by measurement; the person's ask, Dec 6; done Dec 21: two weekly readings in, about 8–9% then 13–14% of the spending, and the reading goes on each week (related: R139, R143, R215)
- [x] R237 Mail at the right moment — a busy agent that waits on its mail is handed it at once, one at work gets it when its turn ends, and a small model holds mail that needs nothing from an agent between turns until its next turn; Codex leads checked their mail 723 times in two weeks for want of it; the person's idea and yes, Dec 7; kept Dec 21: a Codex lead's turn checks mail about 0.1 times, from 0.9 (related: R236, R148)
- [x] R238 The program facts colony rests on, checked at each update
- [x] R239 One processor pool for the whole machine — a test run takes as many cores as it has workers and waits until they are free, short merge-blocking checks first, in place of each project's slot counts and load gates; the load ran 30 to 38 on 16 cores on Dec 8, stretching every run, failing timing tests and killing runs at their limits; a business project's idea (dev report m7aaf62d9), colony's call by rule u005d1eba; read Dec 22: Dec 14 to 20 most runs started at once, so no cores card; not so from the evening of Dec 21, when both builders' tests waited in queues of their own (corrected in roadmap/R239.md) (related: R234, R209)
- [x] R278 The pool weighs memory too: once it has its cores, a test run waits to start while the machine has under 4 GB free, saying so once with what holds the most, and starts anyway after 15 minutes; on Dec 12 another project's 27 GB probe left 3 GB of 39 free beside a release run, and the kernel killed runs for memory, a test killed that way reading as a failure; two projects' dev reports (m861730fa, m600265a5), colony's call by rule u005d1eba (related: R239)
- [x] R365 Each project's own trends watched, with a gentle suggestion to look: where a project's cost, repairs, test runs or waiting climbs well past its own past, its agent gets one line at its next turn and changes something or says why it is fine; plain code, at most one a week; whether it helps is read weekly and its limits adjusted — the person's direction, Dec 23 (g115ea7a6) (related: R146, R158, R349)
- [x] R366 Faults between finished pieces: a new part's plan first names what already answers the same question, and a fresh reader checks the whole product before that version is handed over. Kept after a week's trial: 24 of 25 findings were real, at $1 to $7.50 each (related: R349, R365)

## M13 — The shape for long projects: a vision on one screen, landfalls, a steward

Purpose: projects reach finished versions, however long a milestone runs, each steered by a vision on one screen.
Shown by: a business project's first-use version reached under this shape, and one consequential choice followed from
that version's result into the next: what became possible, what still falls short of the bar and why, and whether the
direction changed (How we'll know: projects reach real use, none absorbed in the wrong thing; architect note
n6d9352bd).

- [x] R240 Colony's vision set by the eight questions
- [x] R241 Two checks from records before the text changes
- [x] R242 The guidance, shorter than now
- [~] R243 Projects take the shape at their next milestone close, not partway through one; a nest that sails together gets its chart when the person chooses (Backbone's: drawn with Accord and agreed, Dec 9), and moves as one at its landfall; colony hands each lead the move at its close; on hold: each project's next milestone close (after R242)
- [x] R244 A milestone's open items counted — now and one, two and four weeks back, nightly from the plan's history, drawn under it and read with the plan; the note that asked a lead to reckon on two weeks' growth retired the same day on the person's word (some milestones are long by design): the reckoning comes at a close; the architect's reading, Dec 9 (related: R241, R243)
- [x] R245 A milestone's own lines read with the plan
- [x] R246 A nest's flagship — the person's idea, Dec 9: a new project can be made a nest's lead, with the lead's posture in its instructions (it holds the nest's shared vision and chart with the person, builds no part of it, weighs each idea against the whole, and brings the nest's decisions as one card), and its nestmates told who leads; Accord already does this by its own vision, and is marked first; the person's yes, Dec 9 (related: R243)
- [x] R247 The nest's register of who owns what, its tags and notices, and the nest drawn as a map
- [x] R248 The roadmap tab, redesigned: three proposals; the person chose the milestone cards
- [x] R249 The Roadmap tab as milestone cards
- [x] R283 A win in the person's own terms, settled early: the vision's "how we'll know" comes from their ranking of contrasting pictures of a win, before the first milestone, not from the agent's reading — from R282; approved Dec 14 (related: R240, R282)
- [x] R346 Scoped leadership in a nest, with a milestone glance, next-turn information and progress judged against the vision (related: R246, R244, R301)
- [x] R349 Let a nest leader guide a project's direction within an explicitly delegated scope (related: R346)
- [x] R353 Notify the nearest responsible nest leader once when a project has stalled with unfinished work on hold and no recorded follow-up (related: R346, R349)
- [x] R354 Start independent approved work in parallel by default and show the lead where capacity could help (related: R228, R239, R353)

## M14 — Find a service and see what setup requires

Purpose: A person or project can find a service, see which details Colony has checked and request missing information.
Shown by: Pick a known service on a phone and request one outside the list. Follow both results in From colony.

- [x] R321 Browse and request services from Connections, distinguishing reviewed setup guidance from registry leads (related: R309, R103)
- [x] R322 Prepare additional service cards in the background from updated listings and requests outside the catalogue (related: R321, R309, R179)

Close, December 17: A fresh reviewer used Settings and Connections on one phone to check Linear and a
missing service. Both results appeared for the chosen project in From colony. The public lookup used a
stand-in in that check. A separate live documentation check returned a screened card. The milestone
covers discovery and setup guidance. Hosted accounts remain off pending R179.

## M15 — A finished change reaches its version sooner

Purpose: What a project has finished waits less for the tests that let it out.
Shown by: Over the busiest project's next two versions, the time from the last change to the version falls under 20 hours,
from 28 to 40 over its last three, with no more faults getting through. Told beside it: how long a finished change of any age waited
(95 to 136 hours in the middle case then), since a version restarted for a newer one hides that.

- [x] R371 Room on the computer for the tests: the person chose Dec 25 to leave it as it is, with no new hardware; the way on is tests that take less (R373), and since Dec 28 heavy runs in the cloud (R383) (related: R239, gate ge76b6f0f)
- [~] R383 Heavy test runs go to the provider's cloud computers, by one command any project can use; short ones stay here. Proven first on the busiest project's whole run, beside the same run here (decided gcf6577b1, rule u944f9b98). On hold: live since Dec 28; the whole run matched in both places Dec 31, and since Jan 1 a release may rest on a cloud run with the tests that need this computer run here (g76eb049e); what it saved is read Jan 11 (related: R371, R372)
- [x] R372 The next full run read once: two more test places and longer limits for the slowest tests stay. It took 12 h 50 min against 25 h 3 min, no test was stopped by its limit, and the other project's runs hardly waited (related: R371, R239)
- [x] R373 What made two projects' tests quicker, in the tests guide: copy a ready-made database instead of replaying every upgrade (Bookflow 18.9 h to 5.5 h on the tests it touched, flowSmith 207 s to 34 s on 27 tests), and what differs on a cloud computer, tried by a fresh reader; it found the phone console losing its keyboard in Chrome, mended (related: R365, R372)

## M6 — Later

- [x] R257 What waits in the person's boxes, at a glance: the Inbox opens on a short outline of what is in Needs you and Ready to try (and set aside), by project and version, so what is there shows at once; the bar counts only cards to act on now — the person's ask, Dec 10; at their look the same day, the full tree (held, building, done) suited the Overview better: it moves there (R258) and the Inbox keeps only what is in the boxes. At their next look the outline left the Inbox altogether: having confirmed a card they were left under it, not at the next card, and the top of the Inbox is for the next card. The tree is the Overview's alone (R258); the bar's counts stay (related: R258)
- [x] R258 The Overview, glowed up: each project a compact row (its state, its version's outcome in plain words, counts of what needs the person, is ready to try, held, building, done) that unfolds to its version's tree, its measures and what waits on the person; quiet projects one line; no internal ids, no blank-looking trend lines — the person's ask, Dec 10 (related: R257, R178)
- [x] R259 On a phone, a project's views (Overview, Roadmap, Library, Showcase, Chat, Console) move from the bottom bar into the ⋯ bubble, with the view shown at the top; the bar's strip goes to the work; desktop keeps its tabs — the person's idea, Dec 10
- [x] R260 A new thing in a project's Showcase reaches the person: when a project adds to its Showcase, a short line in the person's Chat says so, with its title and link, heard with the replies; Backbone's report on Dec 10 went unnoticed — the person's ask, Dec 10 (related: R259)
- [x] R261 Answering a card, smoother: its Next turn / Now choice sits in the card's heading, set before tapping an answer that sends at once, and is kept for every card once the person sets it; a sent card gives way to a big green check while the next card loads in place, as quickly as it can — the person's ask, Dec 10 (related: R214, R257)
- [x] R262 The Roadmap holds the plan; the project's state (its running version as one line with Pause, measures, vision, warning, what waits on the person) lives on its Overview, on a phone and a computer — the person's choice, Dec 10 (gate g8d61c61a, option C) (related: R258, R249)
- [x] R263 Each milestone card shows what was finished and what was added over two weeks, as two bars, in place of the open-items line that rose as a milestone grew — the person's choice, Dec 10 (gate gf7d8c05b); on hold: its try is R262's card (related: R262, R249)
- [x] R264 On a phone, the page's own name at the top left, and the board's Overview link moves into the projects (☰) list; a computer keeps its sidebar — the person's ask, Dec 10 (related: R259, R178)
- [x] R265 New in the Library, and a new milestone, reach the person as a Showcase addition does: a line in Chat and a mark on the view until it is loaded or the thing opened; plain new items get neither — the person's ask, Dec 10 (related: R260)
- [x] R266 A program's update brings a new model's scores at once: a changed version found any time runs the model pass, and a model new to the lineup asks Artificial Analysis then, with a board notice naming it — the person's ask, Dec 10 (related: R238)
- [x] R267 A bar for the whole plan above the milestone cards, with a small line where each milestone ends and each stretch filled by its own done share — the person's ask, Dec 10 ; a row naming each milestone, a check on the finished; approved Dec 11 (note n54eceef7) (related: R262, R263)
- [x] R268 A gentle motion on bars still filling — an unfinished stretch of the plan's and the milestones' bars shows a slow, soft light moving along it; finished ones stay still; off for reduced motion; the person's ask on approving R267, Dec 11 (note n54eceef7); approved Dec 12 (note n132eb62b) (related: R267)
- [x] R269 A small NEW seal on what's new, in place of the item's dot on Roadmap items, Library entries and Showcase cards — the person's ask with sketches of badges, Dec 11; approved Dec 11 (note n4598c4eb)
- [x] R270 A line in Chat for new roadmap items, and for a milestone finished — added items get one line per look (several named together) and the NEW seal until seen; a finished milestone gets a line; the person's ask, Dec 11, following R265, whose reading had left plain items out; approved Dec 12 (note nc2087e48) (related: R265, R269)
- [x] R271 Two agents in one folder, each named by the person, each told the other's name and program — the person's ask, Dec 11; approved Dec 11 (note n28de5f66)
- [x] R272 The Library opens on one list, newest on top, each entry naming its heading; the view by headings is one tap away — the person's ask on approving R269, Dec 11 (note n4598c4eb); approved Dec 12 (note n2bc75331) (related: R269, R265)
- [x] R273 A second name the person calls a project: set on its page or by its agent, it reaches the project wherever a name does (colony send, notes, the project list), and the agent knows it answers to it — the person's ask on approving R271, Dec 11 (note n28de5f66) (related: R271)
- [x] R274 Colony's lines in a project's Chat speak as the project, in the first person (something new in the Showcase or Library, items and milestones added or finished), for Chat and for reading aloud — the person's ask, Dec 11
- [x] R275 The projects Auto reads, chosen in the player — a tick per project; Auto reads new replies only from those ticked, and a project left out keeps its replies waiting in the line under its own name, apart from All, Play all and the pill's count; one choice for every device, and a new project starts in — the person's ask, Dec 11; approved Dec 12 (note n18805942) (related: R110, R123)
- [x] R276 The ready light in the project's own colour — the glowing disc that says a project's agent is ready lights in a light tone of the colour the project chose, on its box, its row and the All projects list; the board's green where it chose none; the person's ask, Dec 12; approved Dec 12 (note ne77b57de) (related: R251)
- [x] R277 The helpers' marks at their work — the small mark over each helper moves a little as its sign does: the hammer taps, the pencil writes, the magnifier searches, the box is carried, the ring turns; the figure itself still, a helper gone quiet not moving at all, and none where the device turns motion down; the person's idea, Dec 12; approved Dec 12 (note n739d8570) (related: R136, R251)
- [~] R256 A lead hands its work out when its program runs short: while a program's week is on course to run out before its reset and another has room, colony tells each lead on it to stay lead but hand its builds, fixes, reviews, tests and investigations to helpers, which the pool places on the program with room, until the reset; Claude's day to Dec 10 spent 70% in leads' own turns while their helpers went to Codex — the person's direction, Dec 10; built and live. Its first night, read from the transcripts (architect note nbfb86a32): the leads' own spend fell, but from a relay of the person's direction 40 minutes before the note; three quarters of the night's spend was one project's helpers, kept on Claude by turbo's stronger pick while the week ran out. Fixed: a stretch, and turbo's hold, last to the reset in a week's last day, and a hold drops turbo's stronger models. On hold: its effect, read Dec 30 from the stretch Dec 20 to 22, when Codex ran short and Claude had room (related: R189, R236)
- [x] R255 Summarize the line: when too many replies wait to hear them all, one tap has a fresh model write what they say, a few lines on the whole and a part for each project, read aloud like a status report, and the replies it covered leave the line as one clearing, with Undo — the person's ask, Dec 10
- [x] R254 A bigger reply box on the Inbox's cards: four lines to start, growing with the words — the person's ask, Dec 9
- [x] R253 Chat's follow off until tapped, and let go on any move away by hand (a page or a scroll, playing, held or between replies) — the person's ask, Dec 9
- [x] R252 Regional voices in Chat: two women and two men for each of eight regional Englishes (32), the person's yes Dec 9
- [x] R251 Tab icons read at a glance: the person picked per meaning (note n0e19d39c): a turning cog (working), a ticking clock (only helpers or commands), a purple ! (needs you), a solid green dot (ready), a red power sign (off), a moon (asleep), a figure per helper and an amber hourglass for a quiet one (related: R136); approved Dec 9 (note n85af30b7)
- [x] R250 More voices in Chat: each other language's pair, six free voices, and a named blend of every voice, picked by ear from three (97 in all)
- [x] R177 A hairline usage meter per provider, always in view, as an option
- Revisit the remaining notices and status pages after the optional navigation trial in R178, when requested.
- [~] R179 Protect new hosted sign-ins and approvals from agents, including at installation, upgrade and restore. On hold: restricted workspaces deferred by g98e4341a until an unmet need warrants isolation (related: R103, R166, R309)
- [ ] R118 Programs reached other than through tmux
- [ ] R79 When a real project runs with two agents
- [ ] R279 A secret scan at push: before colony pushes to its public origin, a model-free check refuses a change carrying an API key or the person's private address; proposed from Anthropic's security-guidance plugin, Dec 12; set aside Dec 23: each push is checked by hand, and a count of Colony's public code since Nov 8 found no key or address
- [x] R280 Helpers held to their brief at the act: a read-only helper can't delete or write outside its own scratch folder; seen Dec 12, when one reading helper deleted its siblings' folder; withdrawn Dec 21: it would not have stopped that deletion, as helpers had no folder of their own; R285 has each helper make one and delete only what it made
- [ ] R281 Cache breaks counted: the usage reading counts requests that re-read more than 100k tokens uncached, by project, so the pool sees where a week leaks; proposed from Anthropic's session-report plugin, Dec 12; set aside Dec 23: R365 watches each project's cost, and a leak it can't explain would be the reason to build this
- [x] R282 What the Scry nest's research gives colony: a reading, assessed with the person Dec 14; its takeaways are R283–R285
- [x] R284 What starts, and why it is next: as an agent marks an item in progress, it tells the person in a few plain sentences what the item is and why it comes next, by a few words in the line every project reads each turn; the rest of Chat stays as it is — from R282; proposed Dec 14, narrowed the same day to the stack of items ahead; the person's yes the same day; built Dec 14, Dec 21 reading found both parts in 103 of 140 starts across four projects (related: R274, R255)
- [~] R285 Colony's guidance cleaned by kind: broken must-holds held in code, conflicts made one rule (four by the person's word), method kept unless shown to cost — from R282; after R283, R284; the edits are live since Dec 21, on hold: read Jan 4 (related: R242, R158)
- [x] R286 A message from the person resumes a paused project, before that turn starts: its held notes, mail and questions come back with it, and its agent is told once; a turn colony starts leaves the pause as it is — the person's direction, Dec 14 (related: R134)
- [x] R287 Builds go to the week with room, at no less intelligence: where another program's everyday pick for a crossing tier is less smart than home's, the pool weighs that program's cheapest pair that is as smart; Dec 14, Claude on course to run out around Wednesday while Codex ended a fifth to a third unused, no Claude project's build crossed for a three-point gap, while Codex had pairs as smart for a sixth of the price; the person's aim and their point that Codex's best score with Claude's, Dec 14; built the same day, both meters last read 99% before their Dec 18 resets, with an earlier reset breaking the Codex comparison (related: R169, R183, R256)
- [x] R288 Model targets from the market's shape: the top score the ceiling, the knee of the price curve the floor, each role's target between, each program's best buy within two points of it, the slider moving the targets — the person's direction, Dec 14 (revised from five-point levels the same day); approved Dec 14 with the gaps filled, and each helper going to the program likelier to leave neither week unused; built Dec 14: phase one (targets, best buys, spread, chores crossing) and phase two (leads move by pace at breaks unless pinned in Settings, the held-week move kept; turbo's threshold falling 12, 9, 6, 3 points over days 3 to 6); read with R287 at the Dec 18 resets (related: R169, R287)
- [x] R289 The plan kept in shape at each plan reading: beside its points, the architect lists items to merge (the same thing, or built in one pass), to split (more than one build or try in one line) and to write out (due soon, too thin to build from); seen in the busiest project Dec 14; the person's yes Dec 14, built Dec 15; kept or taken out by the next five plan readings (Dec 18 wake) (related: R233, R242)
- [x] R290 Turbo and Throttle shown on the project they act on: a band under its name while either acts, and a notice tile when it starts, with its facts and the person's choices (this time: let it run, off until the reset, off for this project, off everywhere; tell me: each time, not for this project until the reset, not for any project until the reset, never), each "off" naming where Settings turns it back on; a basic look first, then a few looks for the person to pick from — the person's direction, Dec 15; started Dec 15; the person chose look B, the pace gauge, and it went live Dec 15 on both bands (related: R81, R288, R291)
- [x] R291 Throttle, Turbo's opposite: while every program a project's work could go to is on course to run out earlier than an hour per day left, plus one, before its reset, the project finishes its turn and waits, let go as soon as the pace allows or a week has room; the person's own messages still go through; not in a week's first day, nor for a program whose reset the person holds. Measured Dec 15 over three weeks: both programs over that line together about 21–32 hours, out together about an hour; Claude ran out alone 2.8 and 3.9 days early while Codex had room. A setting of its own, on by default. The pool places helpers by the same zones: a week on course to leave room wins, a week over the line takes nothing new while another isn't, and between them the cheapest share of a week, pace weighed — the person's direction, Dec 15, with their word on it; started Dec 15, done Dec 15 on its tests; the live reading comes at the first week both cross the line, from each project's .board/throttle.jsonl (related: R256, R287, R288, R290)
- [x] R292 @ mentions in the message box: @ opens the project list; as the first character it chooses who the message goes to, elsewhere it names a project and the receiving agent is told which project and agent it means; a mention never sends by itself — the person's direction, Dec 15; started Dec 15; the person's OK Dec 15 (related: R163)
- [x] R293 Queue a message for Auto from under it: beside play, a button that puts the message at the end of what Auto reads, in the order of the taps — the person's direction, Dec 15; started Dec 15, once the fix for group replies in Auto was in; the person's OK Dec 15 (related: R123, R292)
- [x] R294 Colony's own readings placed by the pool first: the architect's reading goes, among the programs whose strongest pick is within the two points a helper crosses at, to the week the pool weighs should take more (Turbo's week first, a week over Throttle's line last, then the cheapest share of a week, pace weighed); beyond two points the strongest still reads. Since Dec 14 the week cost decided only within one point and the pool's zones never reached the seat — the person's direction, Dec 15; started Dec 15, done Dec 15 on its tests; read live from each project's .board/architect.jsonl at the next readings (related: R211, R287, R291)
- [x] R295 Does the architect's reading change the work: read from what is already recorded, with the bar set before the count; each point a lead took up judged against the plan as it stood before the reading (new or already there) and against what followed (a change or none), and the cheaper comparison reader's notes set beside the strongest's. Its cost so far rests only on the leads' own take-up count — a research project's closing report and the person's direction, Dec 15; started Dec 15; done Dec 15: 151 of 159 readings carried a new, acted-on point, so they keep their place; the cheaper reader's match waits on the side-by-side pairs (related: R211, R215, R294)
- [x] R296 Colony's guidance read for what each instruction closes off: each strategy GUIDE.md and the guides prescribe (how to work, not who decides), the option following it removes, and what it rests on (measured, the person's word, or nothing); a few outside sources on how agent guidance is written; the likeliest to do better as a lighter version tried in live use — a research project's closing report and the person's direction, Dec 15; started Dec 15; done Dec 15: 146 strategies read, the brief's read cap removed on R143's evidence; no live trial now, as the rest are rare or cheap (related: R158, R295)
- [x] R297 How-to-work steps on the person's word, restated as the aims they serve: the 14 procedure instructions R296 found resting on the person's word with nothing measured, read first from live records for whether any visibly costs something; those that do restated as their aim, the steps dropped, a few at a time and watched; fruitless if fewer than 3 show a cost — colony's proposal on the person's question, approved by them Dec 15; started Dec 15; done Dec 15: none of the 14 restated, as they catch things or cost nothing that shows; no new items trace to the finish-time prompt; of 60 built items judged blind, 56 needed and 4 built larger than the need (13% of lines, most of it one item) (related: R296, R158)
- [x] R298 A running helper told one more line: `colony hand --tell JOB "…"`
- [x] R299 Correction lessons in the capped shape: a weekly read per project sorts the person's corrections by kind; where a kind repeats it keeps a lesson, the pattern and its why rather than a rule, at most three per project, a new one only replacing a weaker one, retired when its kind stops or when it fails to stop it; a kind traced to a tool, a test or colony's shape is fixed instead; and the read runs the other way, bringing the person a narrowing of a standing rule applied more broadly than meant, never changing one itself; approved Dec 16 (gate gd91369b4); widened Dec 16 with the success measure colony proposed the same morning (each finished item scored from the records, the score checked against the person's own verdicts before anything is judged by it); done Dec 16: first reads live in 9 projects, 9 lessons adopted; the success measure missed its bar, so the person's own verdicts stay the only measure (related: R297, R300)
- [~] R300 Replay bench: a real moment from a project's history set back as it stood (the project's files at that commit, its board records and its agent's conversation cut there, colony at the version under test), replayed sealed off from the live board, the projects' connections and the internet, several runs with a change and several without, compared blind; first a single moment end to end and its price (checked Dec 16), then priced runs on the correction lessons; moments caught live: a cheap snapshot of each project at every turn, kept where something shows the moment went wrong in a way colony could have helped (a correction, a redo, a dev report, or one I mark), so the moment is set back exactly (takes built and live Dec 16); each kept moment's cause sought by taking pieces out of what colony put before the agent, then a list of alternatives each tried and judged on its own (the person's direction, Dec 16); the first correction lessons came Dec 16; on hold: a change that clears its bar (R313 was tried first and taken out, Dec 21); the person's suggestion, Dec 16; widened Dec 17 at the person's suggestion: compaction's settings (when, how, what it keeps, what it saves) tuned on moments where earlier context decided the next act, each arm working a few turns, then the direction it took and the code it produced judged against the whole earlier context by a judge from the other model family, the person kept out of the judging (their word, the same day), so the compacting agent never grades its own summary; the first change compared there: before every refresh the agent closes in a line each topic that ended and states each topic still open in its own words, open ones given the larger room (the person's idea, Dec 17; built first, at no extra turn where possible); and the quiet refresh's timing re-checked on the history (R193) (related: R299, gate gc89cfb05, R144, R193)
- [x] R301 The architect gives a one-screen overview and up to two questions. Live since Dec 16; kept after two weeks (Dec 31): changes after a reading didn't fall, but they are lighter and it still finds real faults (related: R211, R289, R295)
- [x] R302 Show command lessons and full decision questions once per context window and skip redundant plan and session notices (related: R299, R301)
- [x] R303 A new item first looked for within the open ones: before adding, read the roadmap as a whole; widen an open item the piece belongs in, else place it where it serves; a split's rest may join an open item too (the person's direction, Dec 16; done Dec 16 in guides/roadmap.md) (related: R302)
- [~] R304 Where an item stands in its milestone, for the agent. Test one line at the start showing what else remains, including parallel work. A checkpoint can cover only part of the milestone. The first count left the guide unchanged. On hold for matched replay cases before release. The three Roadmap tab designs are saved for later (g90693035) (related: R302, R300, R267, R263, R249)
- [x] R306 Throttle and Turbo where the person looks: a From colony entry while a project is held, a live countdown to its next automatic turn on the band, the Throttle card at the foot of a held project's chat (above any Needs you), and a mark beside each project's dot in the tab strip and list (speed lines for Turbo, a pause sign for Throttle) — the person's direction, Dec 16, after looking for the hold in the From colony tab and finding nothing; started Dec 16; widened the same day, at the person's direction, to one pace colour for both and each program's bar in its maker's colour, with Throttle's bar showing the expected mark and the comparisons that hold it; done Dec 17 on the person's try (marks and the chat-foot card approved on their phone) (related: R290, R291)
- [x] R305 Threads kept through a dense conversation: whether a look back over the person's messages, at a set moment, finds ideas and asks that went quietly unanswered, and is worth building in — the person's idea and question, Dec 16; done Dec 16, nothing built: in four projects' densest talks none of 137 substantive asks went silently unanswered (4 at the strictest reading, ideas narrowed rather than dropped), and the cause their one look back caught is fixed by cards; dropped by the person's word on colony's card (ga7f4c215) (related: R302)
- [x] R307 Pace automatic turns after one hour and count lead and helper spending through each wait (related: R189, R256, R291)
- [x] R308 Forward a reply to another project: ↩ under a reply, with another project chosen in To, sends that reply whole to that project's agent, marked as the other agent's words and not the person's, with the person's own words if they add any (none needed); the reply's own project, if it is among those it goes to, gets it as a reply as now; in Chat's box and the player's — the person's idea, Dec 17, reusing ↩ at their suggestion; started Dec 17; done Dec 17 on the person's try (related: R123)
- [x] R310 Usage dashboard with program and machine use, pacing controls and live explanations. Approved Dec 17 (ne60e7dfd)
- [x] R311 Clear eligible temporary files after 24 hours and let agents reserve what they still need (related: R210)
- [x] R313 Show the agent earlier answers as it prepares a decision card, so a settled question stays settled even when the work moves to a related item; built Dec 21, never switched on, and taken out the same day (g0a49357f): on Opus 5.6 the saved case finds the later answer unaided (related: R186, R300, R302)
- [ ] R315 Give the agent fresh errors after an edit, so it can fix a mistake while the change is still in view; set aside Dec 21: about 20 late catches in 27,000 edits that week, so a check would save little (related: R234, R239, R302)
- [ ] R316 Have the agent complete one real task in the app before sending a try card, so the person can judge the experience on a working build. On hold: the next try card sent back because the thing failed in use; none since Dec 12 (related: R86, R226, R314)
- [ ] R318 Show a correction beside the original feedback on the next try card, so the person can judge it without searching Chat. On hold: the next try card sent back, since there is no correction to show; none since Dec 12 (related: R226, R314, R316)
- [x] R319 Expand a roadmap status across milestones or on one milestone card (related: R249, R267)
- [x] R320 Keep deferred ideas at the end of the plan and review them before scheduling work (related: R249, R319)

- Revisit automatic routing of late deployment failures if a real failure escapes the pre-review check and its result can be replayed.
