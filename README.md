# colony

**One page to run all your long projects with Claude Code or Codex.** Each project gets its own agent, live in
the browser and on your phone. You see what each one is doing, what it's waiting on you for, and how
far along its roadmap it is, and you steer them all from one board: one project at a time, or several at once.

## Quick start

    git clone https://github.com/5000Stadia/colony ~/colony && ~/colony/start

That's it. It installs colony, checks that Claude Code or Codex is signed in (and stops with how to sign in if
neither is), starts the board and prints where to open it. Then press **+ Add project**: a folder of your own
work, new or under way, gets its agent, which starts by shaping the project's vision with you. You need
[Claude Code](https://claude.com/claude-code) or [Codex](https://developers.openai.com/codex), tmux and
Python 3.10+. With both programs signed in, `start` asks which new projects run on (`colony settings provider`
changes it later).

The board answers this machine only. On your phone you can enable app access per project or use the
board itself through Tailscale with HTTPS (see
[The board from anywhere](#the-board-from-anywhere-safely-tailscale)). `~/colony/start --lan` opens it to
every device on your home network instead.

A project's agent starts working in its own console right away (it spends tokens from then on), and the project
joins the board. On its first turn the agent is asked to make a project picture with its built-in image
tool. If it has none, initials identify the project. In **Project Settings → Project picture**, edit the
description and generate a new picture, or upload a PNG, JPEG or WebP. An upload takes precedence over
a generation already in progress. Colony keeps a small square copy on the board.

There is no setup interview. What only you can choose stays on the front page under **Left to set up** until you
set it or skip it: where a nightly copy goes, reaching the board from your phone, and starting with the machine.
Each line says what colony found here (another drive it can write to, whether Tailscale is installed and signed
in) and the one next step.

**Optional hosted sign-in check.** Run `~/colony/start --check-hosted` to check the account that will run
the agents while starting the board. A plain start skips the check. Nothing creates a second login, installs a
system service or changes permissions. For an existing installation, including after an upgrade or move,
run `colony doctor --hosted` under the account that runs the agents. On Linux and macOS the check can list
that account’s sudo permissions without prompting. It reports obvious risks and cannot certify isolation.
It exits 1 while protected sign-ins are unavailable. This release supports service lookup only for new hosted
connections. Existing local connections and provider sign-ins are unchanged.

`colony stop` ends the board and project consoles. Optional repair access stays available;
turn it off separately in Settings. `~/colony/start` brings the board back, and each console returns
to its conversation when you open it.

### If you're an agent installing colony for someone

1. `git clone https://github.com/5000Stadia/colony ~/colony && ~/colony/start` (never `--lan` unless they asked
   for their home network; if they named a program, `colony settings provider claude` or `codex` afterwards).
2. If `start` stops, give them its line as it is (usually how to sign in), and run it again once they have.
3. Give them the local link it printed, and say their first project starts from **+ Add project** there.
4. Leave signing in, keys and Tailscale to them: those need their own accounts and passwords.

### A nightly copy

Until you say where a second copy goes, everything colony holds sits on one drive. Settings → Backup takes a
folder (another drive, ideally) and offers the other drives mounted here that colony can write to;
`colony settings backup /path/to/folder` does the same. Each night at 3:30, or
when the machine is next on, colony packs every project, its own records and the agents' conversations into one
archive there, reads it back whole, and keeps the newest four. A folder on another drive is found by that
drive's own id wherever it is mounted, and with the drive away no copy is made anywhere else: a notice says so
once. `colony backup` says where things stand, `colony backup --now` makes a copy, and an archive goes back in
place as below.

### Moving to a fresh machine

`colony migrate --list` shows the folders, conversations and settings to take, their sizes, and what stays
behind. It also names home-folder files referenced by services or scheduled jobs outside the archive;
copy those separately. For a copy to rely on before wiping a drive, run `colony stop`, then
`colony migrate --pack /path/to/another-disk`.

On the new machine, use the same username and home path, then run
`python3 /path/to/another-disk/colony.pyz migrate --unpack /path/to/archive`. It restores the projects and
their conversations, reports each setup step, and tells you what to install, sign in to and enter again
before starting the board. Provider sign-ins and Colony connection keys stay behind; a project's own key
files travel with it, so keep the archive private. Python environments, dependencies and voice files are
made again. Moving to a different home path comes later.

And [GUIDE.md](GUIDE.md): what measured tests showed about running long projects with one strong agent.

## What you get

- **Two board layouts.** Workspace is the default: named buttons along the bottom on a phone and a project list
  you can search. **Settings → Layout** switches to Classic and back. Each browser remembers its choice and follows
  the device's light or dark setting. On a phone, swipe through one row of projects.
  The latest activity leads, followed by a divider and quiet projects. The two you last chose
  come first among quiet projects. Each opens on its last view, and following the player leaves
  your shortcuts in place. Search the full
  list by project or nest. Tap the chart for **Usage**, or **More → Apps** in a project for app icons
  and names. Both layouts share one Inbox and player. Unsent Workspace chat drafts and attachments
  stay in memory while switching projects in the same tab. Reloading or closing the tab clears them.
- **Every project's live console**, in the browser and on a phone (swipe to scroll, a key row for
  Esc/Tab/arrows, full screen). Sessions run in tmux, so closing the page stops nothing, and
  `tmux attach -t board-…` reaches the same session from a terminal.
- **Chat**, beside each console: the conversation as the Claude app shows it, your messages
  in bubbles, the agent's replies in full, each run of work folded to a line ("Ran 6 commands, edited 2 files · 2 notes")
  that opens to the steps and the short working notes the agent said between them (reading aloud leaves those
  out; a background command shows once it finishes), and a choice on its screen as buttons. What you
  send goes into its console; sent while it works, it shows faded as queued until the agent takes it up. Claude Code
  holds it in its queue, with **Send now** and **Edit or reorder**. Codex takes it into the running turn, or, behind
  a `!` shell command, as soon as that ends. A message its console can't take at that moment (a choice on its
  screen, something left in its box) waits at the end of the conversation with why and a Take back button, and goes
  in by itself, first sent first. It reads
  the session's own transcript, so it costs nothing, and the Console tab is a tap away. Typing @ in the message box
  (Chat's or the player's) opens the project list: as the first character it picks who the message goes to; anywhere
  else it names a project, and the receiving agent is told which project and agent is meant and how to reach it.
  Under each reply, copy, reply, play and queue (it puts the reply at the end of what Auto reads, in the order of
  the taps; in All and History too), and beside its time how much context the turn left in use ("58k context"), as the agent's own program
  counted it, read from the same transcript: play reads everything since your message aloud at the speed you pick.
  Reply keeps the message you're answering just above the box, and you can scroll through it as you write.
  Auto reads the oldest unheard reply from your selected projects first, even after a long break.
  If your phone blocks sound, tap to resume. ⏭ steps to the next part of a reply (the prose between its runs of commands), and past the last
  to the next reply; ⏮ restarts a part, or early in one goes back a part, across replies too; the phone's lock
  screen does the same. Settings → Reading aloud (or `colony voice --setup`) installs Kokoro, a natural voice made on this machine (about 500 MB, free,
  nothing leaves it), with money, dates, times and units said as a person would ("$100" as "100 dollars");
  without it, the phone's own voice reads. A web page a project made, opened from the board, has colony's bar at its
  bottom right, tucked as a small tab until you tap it, so it covers nothing of the page; out, its round **▷** reads the page in the project's voice at your reading speed, with ⏮ ⏭ beside it, a speed button
  (the board keeps your speed, so a change there holds everywhere) and ✕. Drag the bar anywhere: let go, it keeps to
  the nearer side; push it past an edge, or tap ✕, and it tucks there as a small grip tab, which a tap brings back (drag the tab along the
  edge to move it).
  Each page starts tucked, at the side and height you last left it on that site. Settings →
  Read aloud, off, takes every play button and the player away, on the board and on those pages. Beside the ▷, **⌖**
  points: tap it, tap any thing on the page (once; a tap on another thing while the box is open points there instead,
  keeping your words), say what to change ("make it blue"), and your words go into the project's
  Chat as your message (**To:** another project if you choose), with exactly what you pointed at folded under them; a
  console that can't take a message just then gets them as a note. The same bar sits over the apps projects serve through colony while they are
  built: colony's relay stands between Tailscale and each app and adds it to the pages it passes to you alone (by your
  tailnet login), everything else as it was; an app's box is the board's own, so nothing on the page can write in your
  name. Settings → Point and say turns it off, and the apps are reached straight; each project's Settings has the
  same switch for its own apps and pages. On a phone, a round **•••** at the board's bottom right fans out **Apps**, a
  sheet of every project's live addresses (each started when tapped, if it isn't answering; each app under a name of
  its own, the project's or the one you give it with Rename), and, in Dev mode where
  colony is itself a project on the board, **⌖** to point at a thing on the board for colony's own agent. It keeps
  clear of the message box, the player and a chat's Needs you, and tucks to the edge while you scroll. The player's Follow switch shows
  lines of text with the one being read marked: lit while the page follows the reading, struck through while it
  doesn't. Following, the sentence being heard glows softly, and the page turns before it reaches the player. Scroll back up,
  or on past it, and Follow lets go, its switch struck through; one tap goes back to the sentence and follows again. A reply
  stays in the line until it is heard, skipped or cleared, wherever you have seen it.
  The attachment **+** opens photos or files on the first tap while typing, keeping the draft and selection.
  Sending checks that the native input cleared before reporting success. Long pasted-message previews on
  Codex and Claude are recognized and retried safely; unrelated drafts, choices and unreadable input are held.
  Each refresh loop keeps one request in flight, and status requests share a short-lived snapshot so slow
  responses cannot pile up work. Codex chat history keeps the metadata needed to show tools and background jobs,
  rather than retaining and reparsing their full output on every refresh.
- **Pictures, PDFs and tables in Chat and document readers:** a corner button opens a fullscreen viewer that stays open through
  phone rotation. Start fitted to the width, zoom to 1.5×, 2×, 2.5× or 3×, and scroll within the viewer.
  Pictures and PDFs have Download; closing returns to the same reading position. Files opened from the
  Workspace use these controls too. Reader tables scroll within their own area, and Back and Project links
  keep the reader with the project it came from.
- **Follow is a switch you set:** the mark beside the headphones (and in the bar while something is read). On,
  the page goes to what is being read, from anywhere on the board, and to each sentence within a reply. Off, the
  page is never moved and the sound goes on. It turns itself off when you change the page by hand, while a reply
  is being read, to anywhere but that reply's chat; tap it on and you are back at the sentence being read. Words
  you typed on a page and have not sent keep the page where it is. Crossed-out headphones indicate Text only
  mode. History opens at the bottom, with the newest entries last. Typing holds
  playback while its bounded audio buffer keeps preparing, ready to resume from cached or in-flight clips.
  **Read status updates** is off by default across devices. Auto, Play all and continuous playback from a
  queue or History row skip notices of what's new in the Roadmap and Library. Tap a notice to hear it individually.
  Switching this on lets Auto read new notices and includes notices in continuous playback.
  The Auto menu has a large Pause/Resume button: new replies keep queuing during a pause, ready when you resume.
  After three hours without a touch on the board, from any device, Auto pauses by itself; one tap carries on.
  **Summarize** writes up the waiting replies shown and reads that before the rest of the line. Ask for several, one
  project after another, and they play in the order you asked.
  Coming back after half an hour or more to five or more waiting replies, the resume button offers three ways on:
  summarize them and carry on, play them all, or skip to new ones.
- **Project names:** use the pencil beside a name to change it. Its agent is told to carry the name through
  the project and handle folder names and references where practical, keeping access and history working.
  Agents can rename their own project with `colony rename "New name"`; those changes are recorded as theirs.
  A project can also have second names (its Settings, or `colony rename --also NAME`): mail sent to one reaches it,
  `colony projects` and its page show it beside the name, and its agent's instructions say it answers to it.
- **Universal Remote** is off by default. In a project's Settings, choose On and save. The change takes
  effect when that project's console next starts. Claude Code then uses the Claude app. For Codex, return
  to the project's Settings and select **Connect to ChatGPT** to get a pairing code. Only you start pairing.
  Settings → New sessions can change the default for each program. Projects with an explicit choice keep it.
- **Repair access:** Settings → Agent programs → Colony repair access can keep one native Codex connection
  for the installation, independently of project cards and ordinary project consoles. Enable it,
  then pair once in ChatGPT using the fresh code shown on that page. Its detached host survives board stops
  and restarts, so you can ask Codex to repair Colony through the app if the board breaks. It starts no AI work
  while idle. The machine must remain online and Codex signed in; other agents can keep running locally.
  This uses Colony's tested Linux native Codex integration, subject to the account's Remote Control availability.
  It is off until enabled; disabling it lets active repair work finish before stopping the host.
- **Document audio:** readable text and Markdown files have Play document at the top, beside Edit for pinned
  text. Playback uses that project's assigned voice, with a section queue, section jumps and replay.
  Large documents are read in small chunks. Auto waits during document playback and
  resumes afterward, respecting pause and Auto Off. Document playback uses the current page session;
  the interrupted Chat reply remains saved. The player's **History** shows recent replies played, read or skipped.
  Under the project's name, the player's second line opens with the day and time of the message being read.
- **The front page:** it opens on what needs you (from every project and from colony itself), each program's week
  used and when it resets, and **Catch me up**. Then every project, those waiting on you first, each saying in plain
  words what it is doing and what comes next, or what it waits for; its measures; and what it needs of you right under
  it, answered there with a tap or a reply. Projects at rest (paused by you, or with nothing approved to build) fold
  into one line at the foot.
- **Waiting on you:** decisions a project put to you (gates, each with tap answers, **Choose for me** where
  none is recommended, and **Choose for me, now and for questions like this**, which tells the agent where your line is), a question its agent says it is asking
  (`colony needs-you "the question"`; a question mark alone is just talk), choices on its screen, and work ready for
  your OK. Each ends in the one question it needs you for: one sentence, a yes or no where it can be, else the
  choice and what decides it, with the brief above it; your answer carries that question back, so the record says
  what was approved.
  The top bar is the **Inbox**, with its count always in view (it glows while a project needs you; beside it, what is
  ready to try and, outlined, what colony itself asks, such as a connection to approve), and **Settings**.
  Settings opens with a direct link to **Connections**. Five groups show current values under each row.
  Find **Reading aloud** under **Sound & alerts** and **Default intelligence** under **Agents & models**.
  The board remembers which rows you left open on that device.
  To open **Usage**, tap the chart at the top, or in Classic the list at the left of the project tabs and
  then **Usage** beside **Overview**. Settings → Usage also has a direct link. Along the bar's foot (on a desk, across the window's top) runs a hairline for
  each program: its week used, each project's share in its colour, the rest empty; Settings turns them off. A tap on
  them opens **Usage**: each program's week and who spent it, beside this computer's processor,
  memory, test slots and disk. A chart draws the week so far over the even pace to its reset; touch it to read one
  moment. On the header, Usage, Throttle and Turbo bars, white marks even pace and black
  marks actual usage. Throttle uses a single colour per provider and a stronger outline around the white mark.
  Everywhere else each project’s colour includes a shaded end for Colony calls it triggered. The token tables
  count those calls once under **Colony itself**. Shared calls and older usage without a project stay separate.
  Leadership’s seven-day view shows direct tokens plus linked overhead, including cache reads.
  First on Usage, a switch leans new helpers toward one program until its week resets, or leaves them on Auto, which
  sends each to the program furthest behind its pace, or, where they are within two points of each other, to the one
  the job takes less of. Under the weeks you can enter the manual resets you hold and when
  they expire. At each weekly reset a message says so, and whether that week looks like one to use a reset. Main agents
  stay where they are, and one moved because a week ran short comes back once that week resets.
  The pacing controls show when Throttle or Turbo is active, what each setting does
  and how to change it. Throttle checks weekly pace after the first hour, for the programs you choose in Settings. When usage runs ahead, it spaces
  automatic turns using the work of the main agent and its helpers. Current work continues and your messages
  go through immediately. Colony recalculates about once a minute. After a full usage scan, gaps between
  replies within a turn count toward the wait, allowing a minute for each new burst. Task reports during
  a wait keep earlier usage in the calculation. At zero the next automatic turn waits for a usage check,
  so late helper usage can extend the wait. The pause bars overlay the project status
  icon, and Turbo lines trail the project's icon: bright while Turbo pushes the project, faint while it is on with
  nothing to add (a tap says why). Pacing stays on the board and out of the Inbox.
  **Inbox → From colony** links to each new model when it first appears on the Usage graph.
  Opening the link previews the model without changing Auto.
  From colony flags a week marked for an early reset when it is spent. The Inbox
  has three parts, Needs you, Ready to try and From colony, and over its cards a chip for each project with any, a tap
  showing that project's alone. A card from a project is headed by the project's picture and name on a wash of its colour
  (its initials where it has no picture), there and under See all. You can approve, deny or remove a connection right on its audit card. In the Inbox one item fills the page, with what you
  need to judge it (why it is asked, the item it belongs to, what the project showed for it, a demo's address and its
  pictures one tap away) and its answers. A decision's card is its own short report, written by the agent that asks:
  the situation behind it, each answer you can tap with what speaks for it (+) and against it (−), and the agent's
  recommendation with why that one over the others, so you answer from the card without reading Chat. A version
  ready for your OK says what its agent already checked, as done, and then only what is yours to look at. Each card has one **Open**: the link its agent gave, else the address or
  board entry its words name, else the project's live site. Colony checks that address as the card goes up, and
  tells the agent at once when it would open only on this machine or nothing serves it. **▷** on the card reads it aloud in its project's voice. Answer, and the
  next appears. The order is built in: an item with a
  deadline leads from the day before it, the nearest first; then whatever has waited longest. **Skip for now** sends an
  item to the bottom of the stack; **Hide until** takes it off every list for some hours, or until the day or time you pick. **‹ ›** step back
  and on through the stack, and the count above the card ("2 of 5") picks any card by its place; it still opens on
  the top card, and what you do on a card keeps you at its place. **See all** opens the whole list, project by project. Colony's own notices
  (a project closed, a console that keeps freezing, a folder followed where it moved) sit above it, each with
  Dismiss, for a week at most.
- **Message**, at the top of every project: type or paste into its console as if you were there,
  or have its agent write to another project. Attach a file from your device or the project.
  Wrapped Claude input is recognized as a draft, while actual menus retain their send guard.
  Colony records its own inserted prompts so a failed background message can be recovered before your next send.
- **The roadmap** shows progress across milestones. Tap a status count under the progress bar to see the
  matching items grouped by milestone. Tap it again to collapse, or tap another status to switch. Each open
  milestone has its own counts and an **All items** list.
  **Tree** opens the plan on a zoomable canvas. Solid branches show named prerequisites, dashed lines
  show sequence order, and independent items stand apart. Tap a card to see its links or open the item.
  Use the milestone picker to jump or the target button to return to current work. **List** returns to the cards.
  **Later** holds deferred ideas at the end of the plan. The agent saves each as a plain bullet in `ROADMAP.md`
  so it stays out of progress counts and schedules. When planning resumes, the agent compares the notes with
  planned and finished work. When the agreed work runs out, you choose which remaining ideas to plan.
  Existing numbered entries keep their history. Item details live in `roadmap/R#.md`.
  Each item shows when it was created, started and finished, read back from the roadmap's history in git, and a
  finished one what it used: its share of each program's week, the agent's and its helpers' (`colony jobs R#`
  lists each helper's job, its cost and how it turned out).
  A milestone can name its kind (menu, lanes, findings, sections) and is drawn as one; only a sequence implies an
  order. Open a milestone for its items by title, grouped Doing, To come and Done; **Do this next** or **Leave for
  later** reaches the agent in a tap. Shape hints, read by rule from the plan and its history, flag drift (a
  sequence often reordered, an item stuck for weeks); the agent hears them as a milestone finishes and can settle
  one with its reasoning until the vision changes.
  At a milestone close, a different lead model more than two Intelligence Index points above the plan’s
  reference prompts one check on the lead’s next turn. Smaller gains can accumulate. Colony compares measured
  launch settings on the same index version. A missing comparison or a release announcement alone prompts nothing.
  The lead can simplify upcoming work or revisit an idea whose old limitation has lifted. It keeps the quality
  checks and asks you before changing the promised outcome. No new session starts for this check.
- **A weakened test is caught:** a commit that takes assertions or tests out, puts a skip or a forced pass in,
  or deletes a test file, and says nothing of it, is put to its agent by rule: restore them or say why. Until it
  answers, it shows with the project's open notes.
- **Measures:** a number that shows the vision coming true (a novel's words, a model's fidelity, the longest run),
  with how it's taken: a command, or a small separate model's judgement. Colony takes it at each push and finished
  milestone, in its own copy of the project, never from the agent's say-so, and shows it against its target with
  its trend.
- **Warning signs:** whether colony's own changes are making the work better or worse, read from what it already
  records: outcomes, friction (corrections, repairs, reopened items) and cost, kept apart, each with its evidence.
  Unclear cases get a label from a cheap model on a frozen ruler (rubric and model recorded, never relabelled).
  It says "too little evidence" plainly and never shows a quiet week as good. It sits folded under Measures, and
  raises a notice only for a concern its thresholds support.
- **Trends watched.** When a project's cost, repairs, test runs or waiting climbs well past its own usual, its agent gets one
  quiet note asking whether a different way of working would help. It wakes no one, comes at most once a week, and
  "the number is right for this work" is a full answer. `colony friction` lists each one, what the agent answered and
  the same number one and two weeks later.
- **The Workspace:** one place in each project for what is in play and what is kept, with a switch between the two.
  - **Clipboard:** what the project is holding open with you: what needs you, where you could help (each naming the input
    that would help), what is in progress, and ideas for later. An item opens in place with its file, its comments and
    **Your direction**, what you want from it in a line or two. The agent works from the same list. When its memory is
    condensed it gets the open items back with your direction on each, in about 350 tokens at most, and you can read
    exactly what it gets. Answer an item's question there or in the Inbox.
  - **Library:** what you both keep referring to on purpose (a world's places and people, a policy set, research you
    build on), each with why it's kept, under headings either of you sets. Search covers what is kept, shown and
    archived. Keep the few you use most at the top. Tap a title to open it, or the download arrow to save the original
    (a page with separate assets needs those files too). The project's live addresses are listed by themselves. A page in a
    project can send back what you did on it (`colony.send`) as a note to the agent.
  - **Shown**, in the Library: deliverables worth seeing, newest first: what each is and how to see or try it. Comment if
    you like; it reaches the agent, and nothing waits on you. What you haven't opened is under **New to see** in the Inbox.
  - **Archive:** one for both, with how each item ended and its comments, searchable, and one tap to bring it back.
  - On a computer, a file you open stands beside the list.
- **Keep**, the bookmark under a message in Chat: its ideas go on the Clipboard. Untick what you don't want, change a title,
  or start one now. Undo takes them back for ten minutes.
- **The shared vision**, above the roadmap: what the finished work is, and also why you want it, where it
  lands (who uses it, how many, how they find it, on what terms), the edge you bring, and what using it should
  feel like. It directs the work, with you as its guide, and it moves with you: when you redefine it, however far,
  the agent rewrites it in your words, reshapes the roadmap to match and deletes abandoned paths. Beyond your own
  decisions, the agent asks only to realign: when what it finds shows something the vision didn't picture, or your
  taste decides something you haven't seen. The first time an answer of yours shows how you want a kind of decision
  made, it asks once (ask each time, its judgement, or its judgement by your rule) and keeps the answer as a standing
  rule. Its depth fits the project: the agent first asks whether it's a one-off or part of
  something bigger, so a quick report gets a few questions and a long venture the whole conversation, and every
  vision ends in acceptance criteria that test what the work is for. Edit it on the project page or shape it with
  the agent in conversation. Saving tells the agent what changed so it can adjust the work. Details for a few
  items go into those items' descriptions or specs.
- **Nests:** projects that share a purpose share a nest (a business and its departments, a holodeck and its
  parts, D&D and its campaigns). A nest has its own page (its shared vision, projects, links, demos and the
  standards you set for it). Under **Leadership**, name a member and the responsibility you entrust to it.
  For a delivery, the lead coordinates shared priorities until the outcome is delivered. For ongoing direction,
  the lead can shape a project's vision and set priorities within the purpose you specify. Each project owns
  its methods and findings and can bring disagreements directly to you. You have the final say. Before adding an item they flag
  only changes to shared commitments or another project's work. Information sent with `colony send NAME --next-turn`
  waits for a real turn without waking anyone or calling a reader. A decision that needs the lead goes by `--ask`.
  A milestone close brings the direct lead a quiet progress summary. On the first idle check between
  versions in a live console, if started work is on hold with no ready step, pending turn, scheduled wake or decision waiting on you,
  Colony alerts the direct lead once, or the nest flagship if no lead is assigned, or the project itself if it has
  neither. They check who can act and how work will resume. You hear of it only if it takes your decision or nobody
  there can clear it. All holds stay in force.
  For example, `colony nest Studio Audio Film --lead Production --scope "festival cut"` assigns one outcome
  within Studio. `colony nest Studio Audio --lead Production --direction "sound design"` delegates ongoing
  direction until withdrawn with `colony nest Studio --finish "sound design"`.
  `colony nest Studio --overview` puts an excerpt from each project's success criteria or vision
  and its recorded measures beside weekly changes in open milestone items, time in progress, cost and shared waits.
  The lead chooses evidence for the actual task. Counts alone trigger no action. When time or cost stands
  out, the lead can look for avoidable waits or checks that repeat valid evidence. A strong example can help
  clarify the standard without adding requirements. `colony nest Studio --finish "festival cut"`
  removes the assignment. A member can lead one group and work under another lead. During an existing plan
  reading, the architect can suggest a limited change in the Inbox when two holds involving the same projects
  show a concrete cost. The suggestion changes no roles on its own.
- **Since you were last here:** commits, roadmap moves, gates and replies, newest first, until you Clear.
- **Tell projects**, on the front page: write once, tick one project, several or all, and each gets it as your
  own note, the same as one written on its page.
- **Cc and whole nests**, in the message box over every page: Cc beside To copies a message to other projects,
  and each nest is a row in the To list. Every copy's first line says who else has the same words, so the agents
  don't pass them on to each other.
- **Status reports**, from **Catch me up** on the front page: a button (or a schedule you set: every few hours, or a time of
  day, on the days you tick) has a fresh model write where every project stands and what waits on you, numbered,
  with a recommendation for each and its answer live under it. Earlier reports stay in the feed. Listen on any report
  reads it aloud in colony's voice: the overview, then each item, then each project, with ⏭/⏮ stepping between them.
- **Idle sessions:** after a day with nothing to do, a project closes its console; its next message wakes it
  in the same conversation. Notes and mail held by your project pause let it sleep and wait until you resume it; a message of yours to
  it in Chat resumes it before its turn starts.
  While asleep its Claude or ChatGPT app connection sleeps too; the board can still wake it.
- **Safe pause:** at 98% of a program's 5-hour or weekly limit (Settings), its projects land what's
  in flight, save their work and tell you where things stand, instead of being cut off mid-task. Colony
  wakes them at the reset to carry on. An agent at work hears it at its next command; a build colony handed to
  another program pauses in its own conversation and carries on there after the reset. **Past a limit**
  (Settings): where a program would carry on past its limit on your credits, stop (the default: everything
  running there is paused just short of it, its work kept) or carry on, using them. Chat queues messages at the
  credit stop or an exhausted usage window and sends them in order once both windows allow it. **Week limit** (Settings, or a project's own in its place): past the
  share of a program's week you set, no project starts new work on that program; a project that runs on it winds
  down the same way, and the others carry on with the other program.
- **Reconnect from your phone:** Settings → Agent programs → Sign-in status and reconnect works over
  Tailscale for Claude Code and Codex. A sign-out or known authentication rejection shows a reconnect notice
  directly on the board. Open the provider's own sign-in page; Claude returns a code to paste back here,
  while Codex uses a device code and confirms automatically. Cancelled or expired attempts can be retried.
  Cached native status checks run every five minutes, with current console failures noticed sooner; they use
  no model tokens, and do not claim that stored credentials have been validated remotely. Passwords stay with
  the provider; native programs keep their credentials, and short-lived login links and codes are never saved
  to chats or board logs. Existing consoles pick up a successful login when safely idle, one per watcher pass,
  preserving conversations and usage pauses. A successful Claude browser login replaces a saved Colony token.
- **Idle projects sleep:** a project's console with no turn for a day and nothing set to wake it closes until its
  next message (any message in colony wakes it, in its own conversation). After a restart, only projects active in
  the day before colony last ran come back running. While one sleeps, the Claude and ChatGPT apps can't reach it;
  the board always can.
- **Work keeps going without you:** an agent idle a while with roadmap work it can start, and nothing of its own
  waiting on you, is told so once, by rule, at any hour (outside yours, to take what doesn't need you); a project
  can turn it off. If a checkpoint still shows an active goal after ten idle minutes, Colony checks for any
  running turns, helpers or commands before reminding the lead to continue. A recent conversation, a pause
  or a blocking decision still holds the reminder. When a network drop stops an agent or its helpers, colony tells it to
  carry on once the network is back. A console frozen mid-work (its working timer unchanged for 15 minutes)
  is restarted in the same conversation and told to carry on, up to 3 times a day; after that, you hear of it.
- **Projects talk to each other:** `colony send NAME "…"` (`--ask` for an answer, `--quiet` for a
  low-priority note that can start a turn at the idle check), `colony reply`,
  and `colony projects` lists them with their goals, so an agent asks rather than guesses. Sends report
  queued status; known delivery or reply delays return the reason to the sender. Mail stays queued for
  retry, and a session handoff is recorded separately from an answer. Routing and explicit wake requests use
  no model. When another message or note already starts a turn, the whole inbox comes with it. For uncertain
  wake decisions, Colony picks the eligible Auto rote reader with the lowest estimated cost in weekly capacity.
  If no reader is available the message goes through. Otherwise, what needs nothing waits for the next turn. An agent that
  sits waiting on its mail (on Codex) is handed new mail the moment it arrives. Quiet mail waiting on an agent
  idle about 50 minutes is handed over in a turn of its own; past that, or to a sleeping project, the small model
  decides whether it needs a turn now. Each verdict is in the project's `.board/mail-judged.jsonl`.
- **Dev mode** lets projects report friction with `colony send colony --dev "…"` and share a promising
  improvement with `colony send colony --idea "…"`. Use the Colony project's actual address. An idea describes
  something seen during normal work, who else might benefit and how to check. It gets a mail ID and waits for
  Colony's next turn. `colony mail --ideas` lists every open ticket, including ones already read. Open ideas
  also appear separately in Colony's weekly `colony friction` reading. A `colony reply ID "…"` records the
  decision and reason and closes the ticket. Neither delivery starts a turn or needs a model to route it.
  Suggestions never add work to the roadmap automatically.
- **Models chosen from evidence:** Auto picks each role's model and effort from Artificial Analysis's
  Intelligence Index and cost per task (a free key, in Settings), among the models your programs can run; an
  older version a newer one has replaced is left out, and a setting they don't measure isn't weighed.
  With the default settings, a new project starts on the highest scoring eligible model and effort across
  programs. Lower task cost breaks a tie. This is an Auto choice, so a better approved model can take over.
  Explicit choices still apply. Existing projects keep their leads, and later moves still follow the pace and
  handoff checks. For the slider and provider-specific choices, each role aims at a score between a ceiling
  (the top score any program reaches) and a floor (where, across programs, a further point turns sharply dearer).
  The targets are the project's agent halfway, routine helpers a quarter of the way, chores at
  the floor, step-up and consultants at the ceiling. Each program then takes, from its own best buys (settings no
  cheaper one outscores), the cheapest within two points of the target, else the nearest. The Auto slider
  (Intelligence → Balanced → Economy) moves every target by a sixth of that span a step. The
  Models page shows the picks, each model's measured settings, and intelligence against cost, with a switch
  that shows every other model they score, in grey. When one model's own limit runs out while its program
  still has room (Claude Code: "You've hit your Fable limit"), Auto picks the best of the rest until that
  limit resets: stopped consoles reload into their conversation on it and carry on, and come back after.
  A message you send with **Strongest, now** from a project's Chat is answered on Fable, for the one turn that
  answers it, while Fable's week has room (Settings, conversation_model: every message for its turn, or the whole
  conversation until 20 quiet minutes); consultants and the step-up helper keep first claim on that week.
- **Helpers' conversations kept to a useful size (Claude Code):** a helper compacts once past about 350k
  tokens, at a clean moment (just after a commit, a passing test run or a write to its notes file), never
  mid-step, and always past 750k; its summary keeps its brief, the latest decisions and its exact commands
  word for word. A finished helper past 250k isn't resumed for a new round: the next one starts fresh from its
  report, branch and findings. Where the round needs what only that helper remembers (questions about its own
  session), its agent sends the same message again and it goes through, once. Every decision is logged in
  colony's home (`compactions.jsonl`).
- **What only one program can do:** a short list kept with each program (today: Codex makes pictures and reads
  Reddit). Each agent hears what the other can do that it can't, and `colony hand --start chores --needs reddit`
  sends the step to a program that can, before pace and price. A new model's arrival asks colony's agent to check
  the list.
- **An item's running notes:** ordinary routine, step-up and chores helpers on a roadmap item read and add to
  one shared notes file for it (`.board/worknotes/R#.md`, never committed). Colony starts the file, with a head
  that says what belongs (a line earns its place when reading it costs less than not knowing it), and names it
  to each helper as it starts; the lead condenses it as it grows. When the item is done, colony asks the lead
  once, quietly, to look it over: the little that will matter later goes where it would be found (a comment
  or test beside the code, the item's roadmap file, the project's instructions), and the rest ends with the
  item. For an independent review, run `colony hand --start routine --blind` from an empty scratch folder
  outside the project with the brief on stdin. On either program the reviewer starts there in a separate
  session without the project's startup instructions or shared notes. This keeps prior verdicts out of the
  initial context. File access still follows the project's permissions.
- **Two subscriptions, one pool:** when you request a helper in any of the four tiers, Colony compares each
  eligible program’s weekly percentage with its expected use at that moment. The program furthest below its
  schedule wins. If both are ahead, the smaller excess wins. A tie goes to the lower projected share of a week.
  Another program’s model must match the home score or reach the lower edge of the role’s target range.
  Room is kept on each week for second opinions until its last day, and then
  the week is used whole. `colony turbo` and the Usage page say where a new build starts now, and why. A project
  that set its own model or weekly limit keeps it. Each project's lead has a separate
  placement in Settings (Automatic, or pinned to Claude or Codex). For a one-time change, open the project’s
  **Settings** and choose **Hand off to** under **Main agent**. The conversation moves at the next break.
  Existing holds and the placement setting stay in place. This action does not save other edits to the form.
  After two hours of sustained pressure,
  Automatic considers the eligible lead that used the most in the last four hours. It moves at a break, with a
  handoff for the next program. Colony waits four hours before moving another lead for pace and at least seven
  days before moving the same lead for pace. A program hitting its limit can also trigger a handoff. A pinned
  project waits for its reset and a project you paused stays put. Before every handoff, including one you request,
  Colony checks both main models at their selected efforts on the same Intelligence Index. The destination must
  match the current score or reach the low end of the lead's target range. If either score is missing or the
  destination falls short, the lead stays where it is.
- **Parallel work** is the default. Leads keep the priority moving and start independent approved work
  alongside it when that saves time at the same quality. During existing turns Colony can point out
  ready candidates and spare test capacity. The lead checks shared files, test hosts and dependencies.
  This adds no scheduled model calls, extends no checkpoint and leaves usage limits in force.
- **Turbo:** when a program's weekly usage runs behind pace by more than 12, 9, 6 and 3 points on days 3 to 6
  of its week (not in the first two days; on the last, by its hourly forecast, aiming for 99% the hour before the
  reset), projects with queued work can go deeper on approved work or research a topic you type.
  Stronger models are off by default. Alongside the work, never instead
  of it: an idle console with nothing waiting on you is woken, and models change only at an idle reload; an
  agent with nothing worth doing says so (`colony turbo --nothing`) and isn't woken again until its roadmap
  changes. Once a day, with consulting on, the program's strongest model also writes each such project a
  short research advice, apart from its agent: a report in its `research/` folder, with a quiet note.
  In a week's last day it aims for the week used all but entirely by the reset: judged by the last three
  hours' rate, it stays on to the reset while that would leave room, idle projects hear every hour and start
  their next approved items early (where their own rules allow), and no new work is woken while the week
  would run out well before the reset. A model with a smaller week of its own (Fable) stays with the
  consultants and the step-up helper, turbo or not.
  `colony turbo` shows each program's pace. The switches in Settings and Usage allow automatic Turbo per
  program. Each shows separately whether Turbo is active, idle or on hold and why. When Turbo ends (caught up,
  or at the limit), each project it reached gets a note returning it to its usual posture; at the week's
  turn, it is told instead that what it started carries on as ordinary work. Raised models go back at the
  next idle moment.
  In **Settings** or **Usage → Manual resets**, turn a provider on for one reset, or set how many
  you have and when they expire. Colony shows a target for reaching 100%, favors that provider for
  comparable helpers and alerts you in the Inbox when you need to redeem a reset. You redeem it
  with your provider. Claude refills keep the scheduled renewal, so the target makes room to use
  the final refill too. A Codex refill starts a fresh week. Colony recalculates from the reported
  allowance and renewal date. Normal renewals keep your count. Turning the switch off cancels the plan.
  Project limits, credit stops and your Automatic Turbo setting still apply.
  When the forecast shows capacity will expire, comparable helpers favor that week ahead of a cheaper
  provider awaiting a manual reset. To extend a temporary preference to every comparable helper tier,
  use `colony turbo --prefer PROGRAM --nest NAME --until HH:MM --all-tiers`. This includes small tasks
  and second reviews. Consultations use one family during the window. Leads keep their programs.
  The preference ends at 99%, reset or the deadline, whichever comes first. Usage stops may apply sooner.
  Add `--only` to prevent new helpers from falling back to another program during this window.
  A tier without an eligible match has to wait. Running workers continue.
  Only with the person's authorization, add `--replace-routing PROJECT --why REFERENCE` for an exception to
  that project's existing helper pins and week limit. Saved settings stay intact and later edits take priority.
  Check active preferences with `colony turbo` or clear one with `colony turbo --prefer off --nest NAME`.
  An optional trial runs for one program's current week. Use `colony turbo --reminder-trial PROGRAM` to
  let each idle lead on that program check once for previously approved work missing from an empty queue.
  It runs only in the final day when Turbo forecasts spare room. Pauses, pending decisions, reviews and
  provider choices still apply. The reminder grants no approval. See reported starts, empty checks and
  unanswered reminders with `colony turbo`. The trial ends at reset or with `colony turbo --reminder-trial off`.
- **Connections:** outside services your projects reach (an eBay account, a mailbox), each an MCP server colony
  starts on this machine, with no gateway or outside account in between, and only in the projects you give it
  (Settings › Connections). Enter keys there, never in chat. Local connections store keys under your system
  account, so programs running as you can read them. A
  tool it holds (one that sends, lists or spends) waits for your tap on the board; the agent hears how it went.
  Your own connectors from your Claude sign-in (Gmail, Drive), and the apps of your ChatGPT sign-in for Codex
  projects, are given project by project the same way. An agent adds one with `colony connect --add` (or keys
  only, for its own script: `colony connect --with NAME -- COMMAND`); before you're asked to approve it, colony
  audits it: a fresh model of another family reads the pinned package's code, without running it, and weighs it
  against the asking project's work. Unsafe is refused and the agent told why; a poor fit is shown to you, yours
  to approve anyway.
  **Named accounts.** Under Settings → Connections, open an approved local connection that takes keys.
  Choose Add account and enter a short label and the keys. Select Assign to a project, tick one or more
  accounts and save. Assign the same account in another project to share it. Projects get separate tool
  names for each selection. For scripts, use the exact name shown by `colony connect --list`. Saving no
  accounts switches the service off for that project. A missing selection never uses the default account.
  Account choices apply when the console reloads at idle. The Inbox shows which account a held action uses.
  If the account changes or becomes unavailable, the card warns you and disables approval. You can still
  decline the request and ask the agent to submit a new one. Colony checks again when you tap and before it runs.
  Program-provided apps still use the program’s sign-in. For separate mailboxes, use a local connector
  that accepts explicit mailbox credentials. These settings cannot isolate programs running as the same user.
  Under **Check a service** on Connections, browse or search the local catalogue. **Setup reviewed** shows
  what the publisher documents. A registry listing links to that guidance only when both the listing ID and
  server address match. **Unverified listing** means Colony still needs to confirm who runs the service.
  Select a result or enter any name, choose a project and tap **Check setup**. Projects can also use
  `colony connect --request Linear --about "Review one issue"`. In **From colony**, a card shows the
  publisher guide, setup, possible reads and actions that would need approval, or explains what is unknown.
  The daily directory update rechecks open requests locally. For a missing or unverified service, open
  **Look up public documentation** and type a public service name. Only that separate name goes to web
  research. Screened findings stay on the request as unverified text. Neither kind of check signs in, runs
  a package or grants access. Hosted sign-in is still under development.
  Seen within the last quarter hour (you wrote to an agent, tapped or sent on the board, opened one of its
  pages), you count as around whatever the clock says.
- **A wiser colony:** what one project learns, the next starts with. When you correct an agent, it may
  adopt a one-sentence lesson keyed to the colony action it's about, and agents see it as they take that action,
  once in each context window (`colony lesson`); you can retire any from the foot of Needs you. Research one project did is kept for all in a
  shared library with a date to look again (`colony research "words"`, `--add FILE`). An agent can flag a
  roadmap item for research; as the item starts, colony tells it to look there and research what is missing. Web
  research runs in a locked room (`colony room`): prompt in, text out, with search and page reading only, in an OS sandbox that sees
  only its own folder and public names. Every call is logged, and the result is screened for text aimed at the
  reading agent before one with tools reads it. Your standing orders to a
  project are kept by colony and handed back at every session start, after a compaction too (`colony rule`).
  Scheduled context refreshes wait for the current reply to finish before asking the agent for a carry-over.
  Agents also close each topic as the conversation moves on (`colony topic-closed`, settled or parked), and say in
  their own words where each open topic stands (`--open`), which a refresh carries forward with more room. They
  learn of it only from a reminder at 150k and 300k tokens, since below 150k clearing saves too little to repay
  the compaction. Colony clears the closed topic from context at the agent's next pause, and
  Claude's summary is steered toward what the open work needs.
  Codex's own compaction turn preserves completed recent exchanges without treating that empty turn as unfinished work.
- **History by section:** each project's conversations are cut where their program compacted them. Each section's
  words are kept in colony's home, outside the project, and a light model titles it in one line. An agent lists,
  opens and searches this ledger with `colony history`; `colony history --item R2` gives an item's dates, the sections
  from its time and its commits. Colony names it after each compaction. Before Claude Code's 30-day cleanup
  reaches a conversation, colony keeps the current one fresh and a compressed copy of any other.
- **Scratch that expires:** what agents leave in temp (each project's own folder in `~/.colony`, which a restart of the
  computer doesn't empty, and straight in /tmp) is cleared
  after 24 hours untouched, the default in Settings. An agent keeps something longer by its own choice
  (`colony scratch --keep PATH --for 3d`, renewable, two weeks at most a time). Whatever a showing,
  Library link or running service points to, and anything in a project's own folder, is never cleared.
- **Usage limits:** an agent the limit stopped mid-work is woken when it lifts, from the limit's own message on
  its console, and told to carry on where it stopped.
- **Today:** each project's page for your day, made from colony's records at no token cost: what landed since
  you last looked on an earlier day, the day's decisions numbered, and the queue.
  Answer by number in one box (`1 yes; 2 email`). An agent may name a default, which you can take in a tap; nothing
  stands because you skipped it, so every decision put to you waits for your answer. Needs you lists every project's
  numbered decisions in one place.

## How it works

`colony track` (or Add project) puts a short protocol in the project's `CLAUDE.md` and installs Claude
Code hooks. The agent keeps `ROADMAP.md` current, puts decisions to you with `colony gate`, marks work
ready with `colony ready`, and records what it did with each of your notes (`colony noted`). The hooks
hand it your notes, answers and mail at the start of each turn, so nothing relies on its memory. The
board reaches a session by typing into its console, never over something you have
half-typed there. The board's record of a project is in its `.board/` folder.

At consulted decisions, gates show the relevant recommendations with their sources.
Accept or reject each point, with an optional comment; only accepting a change allows
the consultants' checking round. Choices and revisions stay in the decision's record.
[How agents link consultant points to a gate](docs/consultation-gates.md).

The architect (`colony settings architect on`; off by default) has the strongest model here read a project's plan as
one, in a fresh read-only session: once at first, then as each milestone closes, or for one that runs long once about
$600 of work is at stake since; at most one plan reading a project every six hours. A plan reading shows the
project's agent its project as one thing on one screen (what the vision asks, how the plan serves it, how its parts
hang together, how the work has gone) and asks at most two questions: nothing is owed back, and the agent takes up
only what it judges worth it. A reading may name two open items to see before they are built, and an item in trouble
(back twice from finished, its helpers' work corrected twice, or costing four times the usual) gets a diagnosis of
its own; the agent takes each point of those up or names the fact it lacked. It runs on the strongest model of any
program with room in its week, within the project's own week limits, and waits rather than take a weaker one.

    colony board [--lan]     start the board (this machine only; --lan: every device on your home network too)
    colony restart           reload the board after a change; consoles keep running
    colony doctor            is everything up and wired? what to do if not
    colony urls              where the board answers
    colony remote            the board from your own devices, anywhere, through Tailscale
    colony peek NAME [-n N]  a project's state and its last lines
    colony vision           this project's live vision; --history shows its dated changes
    colony tell NAME "…"     a note to a project, as yours
    colony close NAME        close a project safely: it lands its work (finishes what's running, commits), then
                             comes off the board; its files and conversation stay, and `colony track` reopens it
    colony settings          global settings; a project's own with `colony settings --project NAME`

**Settings.** Each project can have its own model, effort, permissions and Universal Remote setting. A blank keeps
the global choice. Adding a project asks how much its agent may do without asking. A new colony's default is
"allow everything" in its own folders, and colony answers the few permission questions a program still asks
there. "Allow all but the dangerous" lets the program judge what's risky and ask only for that (Claude Code's auto
mode, Codex's automatic review). Ask each time, accept edits, and plan only are the rest. The **provider** (the program that runs the agent) is Claude Code or Codex. Another joins
as a class in `colony/providers.py` built on `Provider`, which names everything colony asks of a program, with a
default where colony has one; `colony doctor` shows what each program supplies itself and what it lacks. Every place
specific to one program is marked `PROVIDER:` in the code. What colony relies on in each program (how much of a
hook's text the agent sees, when Codex compacts, how long its shell call may run, its credit fields) is listed in
`providers.FACTS`, each with what rests on it, and read again each night with no model, against a local stand-in for
the program's API; where colony's own folder is a project on the board, a reading that changes reaches its agent as
a note.

**Where projects live.** Any folder can be a project. Folders you put in `~/colony/projects` join the
board by themselves, new projects are created there, and Settings adds other folders that work the same way.

The first time Claude Code opens in a folder it asks whether you trust it: answer once, from the
board (the choice shows as buttons) or the app. The state shown for each session (working, needs you,
idle) is read off its screen, so a change in Claude Code's wording could mislabel it; the lines shown
are always the real ones.

### The board from anywhere, safely (Tailscale)

The board has no login of its own, so never put it on the internet. [Tailscale](https://tailscale.com) (free
for personal use) puts this machine and your phone on a private, encrypted network that only your devices
join; its addresses mean nothing to anyone else. The board answers only your devices, from anywhere.

1. On this machine: `curl -fsSL https://tailscale.com/install.sh | sh`
2. Then `sudo tailscale up --operator=$USER`, and open the login link it prints with the account you'll use on
   your phone.
3. On your phone: install the Tailscale app, log in with the same account, and switch it on.
4. In Tailscale's admin page, under DNS, turn on HTTPS Certificates (two taps; some browser features, like the
   microphone, need https).
5. Back here: `colony remote`. It prints the board's addresses, `https://<this machine>.<your network>.ts.net/`
   among them: whichever `colony urls` prints.
6. Open that address on your phone.

Once it's on, the board refuses every device that isn't yours, the open home network included, so a guest on
your wifi can't reach it: at home your phone reaches it through Tailscale as well. `colony remote --check` says
where things stand; `colony remote --off` puts it back as it was.

A project that runs a site of its own (a demo, a live app) gets an address beside the board's with `colony serve
PORT`. A link to it on the board is looked at when you tap it: if the site is up you are sent straight on, and if it
is down (after the machine restarted, say) colony starts it with the command the project gave (`colony serve PORT
--start 'COMMAND'`) and sends you on when it answers. No agent is involved. If it can't be opened, a page says why.
A link that leaves the board's own address opens apart from it, so the board stays where you were (a phone's
home-screen app has no way back otherwise).

### Leads and completed versions

Each project has one agent responsible for its roadmap by default. If you add another agent to the same folder, choose **Add helper** or **Switch lead**. Shared agents read one canonical Vision and roadmap; the lead assigns individual items when work is split. The completing agent integrates and delivers its tested work, and Colony synchronizes helpers only when they are engaged. A project with one provider needs no coordination setup.

During the Vision conversation, your agent proposes a few useful completed versions and where to pause for you. Codex continues with a bounded native goal; the board shows **Pause work**, the current version and its candidate when ready. Approving a version can stop there or explicitly release a planned next one. Clearing a review card leaves it unapproved. [Mechanics and commands](docs/project-lead-spec.md).

### A fixed build in Apps

For a small static web app, the agent can attach a copy to a version awaiting your review. **Apps → Ready to try**
and the Inbox card open the same copy. Compare the short Git revision at the top with the one you tapped.
The tile leaves Apps when review ends. Approving the version does not publish the app.

To try it on a project with a committed static site, list exactly the files to include, relative to the site folder.
For the pace calculator in this repository, run the following command.

```sh
colony progress --freeze examples/pace --commit "$(git rev-parse HEAD)" \
  --include index.html --include pace.css --include pace.js
```

Open the printed path on your board and test the copy. For a version with an item marked `[?]`, pass the printed
`build:…` to `colony progress --ready` with the same `--commit`, your `--checks` and the review question in `--ask`.
Use `--deployed` only if you also deployed that commit. The trial handles up to 128 committed files totaling
8 MiB, with relative paths, classic scripts, CSS and images. Use local or Tailscale access. The sandboxed app
has no board storage, API or backend connection. Copies stay in the board home under `review-builds/` until
removed. Keep them for as long as the corresponding links are needed.

## The guide

[GUIDE.md](GUIDE.md) is what the tests showed about running a long project with one strong agent:
horizon first, effort, one agent over many, the project as its own memory, when review pays, naming
subagents, and how to test a change before adopting it. It rests on the lab's results, which are not
published.

## What we measured, and on what

Every number in this README was measured on **Claude Opus 5.5** in Claude Code, in September 2026, on
software tasks with pre-registered tests, replicates and a blind judge. A
different model changes the numbers, not the questions. These are the three to answer for it:

1. **Where is the value knee for building to a clear spec?** For Opus 5.5 it is medium. Low → medium
   was the largest gain found (+11 judged points for $0.75, three runs each, one task). Above medium,
   published evaluations found flat or negative returns on common work. CodeRabbit's lower-effort
   configuration caught 51 known bugs against 50, with better precision. Medium matched or beat the
   previous generation's high effort on about half the tokens.
2. **Does effort pay for looking past the obvious** (review, subtle faults)? A little, not reliably.
   Our low-effort reviewers barely looked and our medium ones found real problems. In CodeRabbit's
   13 hard cases, higher effort caught 10 against 8, but not consistently, and the two missed
   different faults.
3. **Do more agents pay?** On well-specified work, no: a reviewer cost 1.2–1.7× for no measurable
   gain. A fresh agent per row at medium was the best value up to fourteen rows. We did not test xhigh
   or max; the published evaluations found diminishing returns there.

Sources: the lab's results (not published); [CodeRabbit's Opus 5.5
review](https://www.coderabbit.ai/blog/opus-5-5-model-review);
[Anthropic's Opus 5.5 page](https://www.anthropic.com/claude-opus-5-5).

## More

Developing colony itself: `colony friction` prints the friction on record across your projects (their reports to colony, your corrections, questions asked again, agents' own statements of a mistake) in one list, for the agent working on colony to read once a week for shared causes. It is a developer's tool for improving colony, not part of using it: no project is asked to run it.

Tests: `python3 tests/run.py` runs the whole suite in parallel, in under two minutes (`python3 -m unittest` with the modules listed in CLAUDE.md runs the same tests one after another). They start no real agent. Tests that need a browser are skipped there, and its last line says how many: `python3 tests/run.py --browser` runs them, once Playwright and Chrome are named as the top of that file says.

MIT licensed: see [LICENSE](LICENSE).
