# Colony roadmap

One board to follow and steer a person's long projects, each driven by its own agent, with colony keeping watch across them.


## Vision

Colony is where a person brings ambitious, long projects to an excellent finish with AI agents, from their
phone as easily as their desk: one person, many ambitious works, carried to excellent finishes over years, by
a colony that remembers why, talks within itself, and gets wiser with every project. Each project is driven by
its own agent, which holds a shared vision with the person, lays the path toward it, and builds each step to
fit it and to make the next easier. The person steers; the agents carry the work, judging with the smartest
models where judgement matters, spending lightly where it doesn't, and bringing the person only what truly
needs them. Colony itself keeps watch across the projects for the person, and their word reaches one project or
many at once, as their own. The colony is more
than projects side by side: they speak to each other, work for each other, carry what one learns to the
others, and hold together over months and years, so the whole stands as a special and impressive execution of
many projects as one system. Colony works from a fresh install on whichever agent programs are there, follows
new models on its own, keeps itself current, and never gets in the way of the work.

- One board: every project, its vision, its path and what waits on the person, readable on a phone.
- The person's word is never lost: notes, direct conversation and the vision reach the agents, one project or
  several at once.
- One colony, not silos: projects talk directly (asks, replies, nests with a shared vision), one project's
  output can be another's input, and each stays coherent with the others and with the person's direction over
  the long run.
- Work for others too: the person can build custom workflow software for their own customers, each one its own
  project from a base primed for it; the customer uses theirs as a web app over Tailscale, hosted by the person
  or on the customer's own computers, and when they ask "can we change x or y", it goes through to the project's
  agent working on it and comes back updated.
- Wiser with every project: what one project shows works, measured, becomes guidance for all, so each new
  project starts smarter than the last; and the colony can tell whether its own changes made the work better or
  worse, not only that each seemed a good idea.
- A research department built in: the agent writing an item, who sees its need best, flags it for research, and
  one restrained guide is ready when the item starts. The guides evolve like a field's textbook from edition 1 to
  edition 30: when an item that used one finishes, its agent is asked whether what it found belongs in the guide, and
  a light model weaves that into the one section it fits, so the guides grow with the agents without making them
  token-hungry; the worthy ones ship with colony for everyone. An item flagged for research where a guide exists
  does both, for thoroughness and to keep the guide; and a guide is used where it has shown it pays and skipped
  where it doesn't, with the reason known.
- Intelligence where it counts: the smartest model for judgement, effort by role, two fresh views at costly
  decisions; no extra spend without substantial gain. The person's subscriptions are one pool: models are scaled
  across every program by their cost and intelligence return, and work is handed from one program to another where
  that pays for itself, never where the handoff costs more than it gains.
- Provider-agnostic: Claude Code, Codex and programs to come, each reachable from its own app.
- Light machinery: guidance as principles the agents interpret, mechanics as exact commands, hard limits in code;
  structure (tests, memory, review, rules) only where the work shows it helps more than it hinders; nothing
  interrupted mid-work.

## Working agreement

Agreed 2026-10-02: before developing or implementing each new Colony roadmap item, present the person
with the proposed improvement, any overhead in use, whether it remains relevant to the current Vision
and what is already built, and Claude's current assessment of whether it is still the smartest next step.
Include any disagreement or better alternative from Claude. Wait for the person's answer before starting
the item; approving a completed version does not release the next item automatically.

The person's words: "Approve on the colony roadmap items however before each new item developed and
inplemented pleasse surface to me the proposed improvement, overhead in use, if its still relevant and
if Claude still agreed its the smartest next step".

Agreed 2026-10-02: keep this conversation and its pending-approval checks scoped to the shared Colony
project. Do not aggregate other projects' approvals or follow their approval acknowledgements here.
Bring another project's information in only for a specific Colony dependency or an explicit request.
Claude's paired review of Colony's work belongs to this shared project.

The person's words: "Additionally, mucking up your context with other projects approvals is not something
that should be a colony board behavior. I probably shouldn’t have. Had you concern yourself with any
updates on any other projects. Let’s just refocus here."

Agreed 2026-10-02: the primary Codex agent keeps its goal aimed at the next agreed pause and refreshes
it automatically when the next scope is authorised or a required check-in is cleared. The person should
not need to issue another `/goal`. This preserves the approval required before each new Colony item;
goal updates do not release unapproved work. This clarifies R71, rather than adding an upcoming item.

The person's words: "Also codex goals should be encouraged to automatically be updated to the next
expected pause.  Im not sure if we specced that in upcoming or not".

Agreed 2026-10-02: completed items need no check by the person. Mark them done once the agent's own checks pass (tests, review); bring the person only nuanced judgements the next item depends on, or what needs their own eye (how it looks, feels or reads). The pre-item proposal above is needed only for an item not already discussed and agreed with the person; one settled in conversation starts without another proposal.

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
- [~] R184 Finished work sorted by default — what the agent's own check settles is done on that check; a notable change only the person's eye or use can settle ends at their try; every project's default, the person's direction, Nov 22 (related: R86, R154); on hold: built and live Nov 22, its live check waits two weeks of sign-offs, on a wake (Sun Dec 6)
- [~] R185 Nestmates hear the person's answers — a project in a nest is told once how many answers the person gave on its nestmates' boards since it last read them, and reads them with one command; nothing is sent per answer; the person's choice, Nov 23 (gate ge3324567) (related: R93, R148); on hold: built and live Nov 23, its live check waits two weeks of use, on a wake (Sun Dec 6)

## M2 — The board: every project on one page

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
- [~] R120 After the drive upgrade, reassess memory and the machine's configuration — done on the new 2 TB drive and 40 GB; 3400 failed the memory test, a clean pass at the speed kept is left, the person's (related: R121)
- [x] R122 Timed wakes
- [x] R123 The player as the unheard line
- [x] R124 The steward goes by the name the person gives it
- [x] R133 History plays onward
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
- [~] R130 One native Codex repair connection for the installation — the person can repair colony from the ChatGPT app when the board is down; waits on their one-time pairing (related: R125)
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
- [~] R169 Two subscriptions as one pool — models scaled across Claude and Codex by return, helpers handed to the other program where that pays, never a live conversation (related: R168, R69); the person's conversations run on Fable while its week has room (Nov 21); on hold: built and live, its checks wait on helpers reaching Codex once its week has room and on the live week to about Nov 28, each on a wake
- [~] R182 Each week used to the full by its reset — as a reset nears, every project with queued work is turned up, the next items started early, so the week ends all but used and work carries on across it; the person's ask, Nov 20 (related: R169, R81); on hold: built and live, its live check waits on Claude's reset Fri Nov 27 (and Codex's, Tue Dec 1, if its turbo is on), on a wake
- [~] R183 New work placed on the program with more room — every build colony starts for a project goes to whichever of Claude and Codex has more of its week left, a week's last day used whole; the projects' hand-set program rules retire (related: R169, R182); on hold: built and live Nov 23, its live check waits on Claude's reset Fri Nov 27 (Codex's week turned over early, Nov 24 evening; next Tue Dec 1), each on a wake
- [~] R189 One project, one agent, any program — a project's own agent runs on whichever program the pool picks by intelligence, cost and each week, switching only at a week spent, where the move pays, never back and forth (switches made tactical at the person's direction, Nov 25); one card, Inbox and mailbox per project, the per-program copies merged back; the agent uses other families on purpose for contrast; the person's idea, Nov 24, approved: build it, trialled on one project first; until then every lead stays on Claude and Codex is used through builds; begun Nov 24 at the person's ask: copies fold back (colony lead --fold), all of them once Codex's week is reset, the pool's choice at each refresh dropped Nov 25 at the person's direction; built Nov 25 at the person's ask: a week that holds a project moves its agent to a program with room instead of halting it (one project moved that evening) (related: R169, R183)
- [x] R190 Past a limit on credits, the person's setting: stop (the default) or use them; and every pause keeps the work: a build paused in its own conversation and carried on at the reset, an agent told mid-turn to stop at a safe point, a turn still at work at the limit stopped with its conversation kept; the person's ask, Nov 24 (related: R169, R182)
- [~] R191 Each job's cost and outcome on record — for every helper job: program, model, effort, the item it served, its usage, time at work against time waiting, each week left at its start, and how it turned out (accepted, corrected and by whom, or redone); two projects' agents asked for it apart, and the person agreed, Nov 25; on hold: built and live, its check waits on a week of jobs (one ran by Nov 25 evening, one project paused until Nov 27), Dec 2 (related: R169, R183, R192)
- [~] R192 A trial of risk tags, with earlier step-up — work at the high end of precision needed or of complexity starts on step-up with its cases first and a separate review; step up at the first evidence of trouble; measured against R191's records; the person agreed, Nov 25, after R191 (related: R191, R169)
- [~] R193 A conversation refreshed before its quiet outlasts the cache — a Claude lead at 120k tokens or more, quiet 50 minutes, is refreshed while its one-hour cache still holds it, so the wake that ends the quiet writes back a small conversation; a third of one project's cost, simulated on a week; the person's ask, Nov 25 (related: R144, R191)
- [~] R194 Each project's own notes on how models do — where a helper's work plainly shows its model strong or weak at a kind of task, the agent says so in a line on the job's outcome; colony keys it to the model and hands the notes back beside the tiers at each session start, so a choice isn't repeated blind; the person's idea, Nov 25 (related: R191, R192)
- [~] R195 One answer to whether a project is busy — what runs for it now (its console mid-turn, helpers on screen and on the other program, background commands, items in flight), kept in one place and read by every notice that depends on it: the idle nudge, the leftovers notice, carry-on, the board's label, the restart's wait; five notices got it wrong over Nov 23-24, each found by a project's report; the person's yes, Nov 25 (gate g3b444e50), with the improvement shown, not only tests passing; built Nov 26, on hold: its live reading, Dec 10 (related: R183, R189)
- [x] R196 A lead switches between items, by the week: back to the program chosen once its week has room, off a week ahead of running out; finished items show their use

## M9 — Consulting at decisions costly to change: the most insight per dollar

- [x] R56 The consult call for each program
- [x] R57 colony consult
- [x] R58 Gates carry the consultants' points, each accepted or rejected by the person
- [x] R59 The rule in every project's instructions, with examples of costly decisions

## M10 — Connections: outside services every project can use, safely

- [x] R103 One colony element through which projects reach outside services

## M11 — Wiser colony: what one project learns, the next one starts with

The person, 2026-10-25, asked: "How do you propose we can improve the wiser per project evolution? Would we have shared lessons for like actions? Would we have a research department subagents that were doing research would reference in conjunction with ?" To the proposal (gate g6e6733): "Add it, start with lessons and the research library". Agent's reading: a lesson is worth most at the moment of the action it is about, the way the hold rule rides in each connection, not in a document read once. Lessons come from evidence colony already keeps (declines, ratings, gate answers, redone work), counted by the steward, and the person adopts each with a tap. Research done once is kept for every project, with a date to look again. No standing research agents.
Measure: adopted lessons the mistake came back despite · count: colony lesson --recurred
- [x] R104 Lessons tied to the action they're for
- [x] R105 A shared research library
- [x] R106 Standing rules that survive compaction
- [x] R107 The board checks ready work
- [x] R131 Q Branch, colony's research department (removed by R159)
- [x] R146 Knowing whether colony's changes helped — a warning system read from what colony already records: outcomes, friction and cost kept apart, labels with evidence, a frozen ruler, exposure marked; shaped with colony-codex; builds after Friday's reset (related: R131, R144)
- [x] R147 Research in a locked room — one standard way any agent or helper researches the open web: prompt in, text out, a profile per provider, an OS sandbox that sees only its workspace, every call logged, output screened before an agent with tools reads it; Q Branch its first user; builds after Friday's reset (related: R75, R131)
- [x] R148 Dev mode: projects report where colony's shape gets in their way
- [~] R171 History kept by section, with a one-line ledger — each project's conversations cut at their compactions, each section stored whole in colony's home and titled in one line by a light model; `colony history` lists, opens and searches it, named after each compaction; done items show created, started and finished (related: R144, R146); on hold: built, tested and live, and a fresh agent with history and git answered all of a blind six-question test; check 4, that quiet projects' conversations outlast Claude Code's 30-day cleanup, waits on its wake (Wed Dec 2)
- [~] R187 A finished item asks what came to light late — one sentence at an item's end: where something surfaced late, by luck or through someone else, and a few minutes' change to how the work is checked would have shown it at once, the change is made then; a tidying look weighed against it; the person's idea, Nov 23, shaped by a project's answer (related: R139, R184)

- [x] R137 Waiting costs nothing
- [x] R138 A helper never wakes its lead just to say it is still waiting
- [x] R139 When a cleanup pass pays — the per-project check; its first pass (the roadmap) measured: paid back in about 2.75 weeks
- [~] R144 Topics closed as they end — the agent closes each topic as the conversation moves on (`colony topic-closed`, settled or parked), and colony clears it from context at the next pause, with a relevance-steered summary; reminded at two sizes; watched live, not blind-tested (the person's call) (related: R139, R143)
- [x] R143 A small roadmap
- [x] R132 A bar for a creative item, picked by the person from real examples
- [x] R140 Guidance arrives at its moment
- [x] R141 Questions in flight only for the unforeseen

## M12 — Work for customers: custom workflow software, one project per customer

- [ ] R149 What colony needs for a first customer's project — on hold: waits for the business project's first client to show what colony must build (the person, Nov 3: the business project takes it from there). Built as a real one shows it: the customer reaching only their app over Tailscale, their change requests reaching the project's agent, each customer walled off from the person's own projects and data; split decided 2026-11-07: the person's business project keeps the business and the customer's app, colony builds the bridge; the request box's contract agreed with that project 2026-11-07 (v1); the release yes and the walls sharpened 2026-11-09 (a yes no agent could write, the signer under its own account, walls at the operating system); then starting a project from a base, the walls and the bridge, as its first customer needs them (related: R147, R94)
- [x] R155 Are colony, the business project and the books project growing into one another? A report, not a plan — three assessments written apart, joined and presented with every difference named: they share a way of working, not a product; keep each whole and join at a few named points; nothing planned and no items opened in any project (related: R149)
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

## M6 — Later

- [ ] R177 A hairline usage meter per provider, always in view, as an option — the person's design, Nov 19; waits for them
- [ ] R178 The top bar and the status pages, redesigned — the person's direction, Nov 19, low priority by their word; waits for them (related: R175)
- [ ] R179 Connections with keys out of the agents' reach, before the first mail or task connector — a project's report, Nov 19; proposed, waits for the person (related: R174)
- [ ] R118 Programs reached other than through tmux
- [ ] R79 When a real project runs with two agents
