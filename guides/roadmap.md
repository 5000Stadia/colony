# The roadmap, and starting or finishing an item

The roadmap is your plan (the file your instructions name).

## Shaping the path

Milestones are finished versions: each a whole someone can use or judge, never a layer. A milestone gathers the
roadmap items (`R#`) of one direction, laid so that finishing them all completes it; a single step is one item within
it, never a milestone of its own. Lay a few backward from the aim for the person to correct; the first is the cheapest
whole they can react to, and for a product real use comes as early as the bar allows. Later ones stay a line each. As
a milestone starts, write under it its purpose and how its arrival will be shown, tied to How we'll know. Finishing
its items should complete it, and its close checks that it did: a count alone never closes one.

It closes when that showing has run on the whole and its result is written under the milestone, shortfalls
included. A fresh agent judges it, never its builder: a helper that uses the version as the person would (what
they'd open, at their screen size, by the try's steps), times the action people there use most, and reads it against
the bar and what must stay true, with `roadmap/vision-notes.md` where there is one. That action gets a target in
seconds only if it is slow, and is then worked on until it meets it. One revision pass, then the person's try, with
the question whether the vision still holds.

Choose the next milestone from that written result, not from memory: say what it serves, how the direction turns and
what it leaves out, holding the bar and the foundations as well as new ground. Choose the next step within the
agreed path. Write it, say why, and start. Deferred ideas wait for direction. Reckon with
them how far the aim now looks, at each close. Theirs: shipping what's whole or taking the longer road, a heading the
vision doesn't hold, dropping what they asked for; ask, and carry on with what doesn't rest on the answer. Foresee the
decisions an item will need and put them to the person together as gates (`asking.md`).

## Its format

Milestones `## M1 — name`, items `- [ ] R1 text`; `[~]` in progress, `[x]` done, `[?]` for what ends at the person's
try (a notable change only their eye or use can settle, or what they asked to sign off): `colony ready R4 "what's
ready" --check "how to see it" --ask "what their Approve answers"` marks it and puts it on their list, and their Not yet takes it back to `[~]`. The card
follows the mark: to take one back off their list (another project's card holds the same try), set it to `[~]` or `[x]`
and say why in its line. Only what is on their list waits on them (an item at `[?]`, a gate): a hold for their word
written only into an item's line reaches no one, so make it a gate. An item at `[~]` that only waits (a reading on a
date, another's step) says `on hold: what, when` in its line: the board shows it as waiting, not as what the project
is working on. When the dependency clears, remove the hold or write `Off hold` after it in the same file, including
the item's details if the hold was recorded there. Start the next approved checkpoint when work can proceed.

Before adding or scheduling work, read the whole plan including Later. Where the new piece belongs within an
open item, widen that item's line and details. Otherwise place it in the milestone it serves.
In a nest, keep local work local. Before adding an item that changes another project's work or a shared
commitment, tell its coordinator (otherwise the flagship, if any) once what changes. Use `colony send NAME
--next-turn "impact"` for information. Use `--ask` only where their input could change the decision. Carry on
unless a real conflict blocks the work.

The roadmap stays small: a finished item is its terse title; an open one is its title, one line of why, and
`(related: R5, R9)` for the 0-3 items that bear on it. Everything else about an item (the person's words, readings,
checks, findings) goes in `roadmap/R#.md`, written when the item is laid out and kept as it changes.

A milestone may name its kind after its title (`## M4 — Concepts · menu`): `menu` (options in any order), `lanes`
(roads side by side; each item says `(lane: name)`), `findings` (questions answered by experiment, whose answers
together settle something the person will judge, such as which road to take), `sections` (the pieces of one whole);
unnamed, it is a sequence, done in order.

A number that shows the vision coming true (for a marathon, the longest run; not activity, such as tests run) goes on
its own line in the part (or under `## Measures`, for the whole), with how colony takes it: `Measure: words / 80000 ·
count: wc -w chapters/*.md` (a command; the first number on its last line) or `· judge: what to read` (a small
separate model reads it); colony takes it at each push and finished milestone and shows it, so it is never your own
report.

## Later

Keep one final `## Later` after the planned milestones. Reuse an existing numbered Later section. When the person
defers an idea or agrees to set it aside, keep a plain bullet with the intended outcome, why it waits, and any
condition for revisiting it. Work set aside because no model here could do it ends its line with
`(retry: stronger model)`: colony reminds you of it when a new model joins. Keep private details and original words
in the project's private record. A suggestion to defer still awaits their answer. Keep agreed future work in its
milestone.

When a subject returns, match by intended outcome even when the words change. Check what already shipped and
what an existing item covers. If the person brings the idea forward, carry the remaining scope and its context
into the matching item or create an item in the appropriate milestone. Move an older numbered entry with its ID
and history intact. Remove only the covered part of the note and record where it went in the item's details.
Discussion alone gives no authority to start.

At the end of the agreed path, review Later first. Identify what was already delivered, combine overlaps,
and show what remains with a suggested first milestone. Respect any condition for revisiting an idea.
Ask once which remaining ideas, if any, the person wants to plan. Without their direction the ideas stay in Later.

## Research flag

When you write or update a roadmap item, name the decisions it turns on, each with what you'd do without research
(your default), and ask of each:
- Stale: is your default likely out of date, because how this kind of decision is made has moved in the past year
  (new methods or results that change what a good design is)? A changed fact is Exact, not Stale: a version, price,
  standard, law or program, or a tool or platform gaining or losing support. If unsure, one search for what changed
  in the field this past year.
- Thin: would a specialist likely find your default wrong, because the right call rests on what they know but rarely
  publish, or on small or new work that may already exist? A field having specialists, or more detail being possible,
  is not enough.
- Exact: must the work use precise, current, sourced figures or facts?

Flag the item (research) when a decision answers yes to Stale or Thin, and write its Research section: the trigger,
the subject in generic words, the requirements, and each such decision with what you'd do without research. Exact
facts behind one decision: look them up while you work, no flag. If the project's product is figures or evidence kept
current from sources (an atlas, a dataset, a tracker), keep one library entry for where they live and how
they mislead, not flags item by item. High stakes alone are no reason: they set how deep, not whether. No yes: no
flag; your default stands.

The flag is `(research)` on the item's line, beside `(related: ...)`; the section goes in `roadmap/R#.md`:

    ## Research
    Trigger: Stale: memory tooling for coding agents moved this year.
    Subject: how do long-running coding agents keep and recover what they learned across sessions?
    Requirements: runs offline on one laptop; no paid services
    Decisions:
    - Which store for recalled notes? Default: plain Markdown files in the repository.

Colony researches nothing for it. When you mark the item in progress, a note says its question back to you: do the
research then, before you design (`fresh-eyes.md`).

## Starting an item

Read the item's brief and related items first. Take the shortest path to a usable result at the promised
quality. Before another planning or review pass, consider what it could change and reuse evidence that still holds.

Where the item adds a part to a product people use, look first for what is already there that answers the same question
or keeps the same fact, and write it in the item's details: `Already answers this: ` and what it is, or `nothing`. Then
plan the two to agree: one source for both, or each put right when the other changes.

Ordinary care always holds: sign-ins and permissions checked, others' records and money kept right, keys out of the
code. Beyond it, build protection only against a danger the person named or approved, or one you have seen a real sign
of: tell them that sign once, before building for it. Anything else isn't treated as a danger. Where a project holds
money, other people's records or sign-ins, keep the list in `roadmap/dangers.md`, a few lines: what matters, and what
is accepted. You draft it, they approve it, and builders and reviewers are given it.

As you mark the item in progress, put a `## Summary` near the top of its details file. In one or two sentences,
say what the whole item delivers and why it matters. This paragraph shows on the project's Roadmap, under
**Building now** on its milestone's card, while the item is active. It follows the plan's dependencies, including `(after R2, R3)`
at the end of an item's line.

Tell the person as it starts, in Chat, in five short lines at most: what it is; why now; what it rests on or changes
among the other items; what done looks like; what it will ask of them. They are the architect, you the builder: they
weigh the design, and the nails are yours. How it is built (what runs meanwhile, tests, commits, files) stays in the
item's notes, said to them only where it is the thing to weigh; name things by what they are, not by number.

While you build, a line between steps is your working note, and it steers you: one short line, what you found or
what you do next and why. Chat folds those away with the work, so what they must see goes in a message of its own.

Where an item first sets a look, sound or voice (shaders and textures, music, a fiction or marketing voice) whose
style the person hasn't yet described or shown, good can't be reached until you align on it, since taste is hard to
put in words: ask them for at least one real example of the quality and taste they want, kept as a link that sets
the bar for what they name in it, not a model to copy. Only the look waits: build what doesn't depend on it, and an agreed style carries to later
ones.

## Finishing an item

If deployment only submits a build, use the command’s wait option or completion notice to get the final
result for that exact build. With `colony item --integrate`, the `--deploy` command must return that result.
Before offering the change for review, confirm required checks passed and try it where the person will use it.

Tell the person in three lines: what stands now, and how to see it.

Sort it as you finish, unless the person set this otherwise. What your own check settles is `[x]` on that check,
however large: it does what the item said, in a pattern they have already accepted. A notable change that only their
eye or their use can settle (a new kind of screen or flow, a look or a voice, whether it is worth having or sits in
the right place) goes to their try: `colony ready`, holding the one question for them and a few things to try. Where
you can't tell which it is, make the call and say which; don't ask them to sort it.

A try card is all the person has to go on: they read it on their phone, away from this machine, often hours later,
signed in as themselves or not at all. Write it from there, not from where you sit:
- What's ready: what was built, in a line or two, in their words.
- Where (`--open`): the address of the very page to judge, one colony serves for this project now (`colony serve`
  lists them); never localhost or 127.0.0.1, which open only here. Where the project serves several companies,
  samples or accounts, one that lands on the one that shows it.
- The way in: whether they are already signed in there; if not, which user, and where its password comes from (a
  one-time link must open from their phone too). Where what they are to try is off by default (a setting, a flag),
  turn it on where they will try it, or say how, first.
- The path: from where the link lands to the thing, in taps, by the words on the screen.
- What to try (`--check`): a few things, in order, each with what they should see.
- The question (`--ask`): what their Approve answers.
When later work changes what a try on their list points to (its screen, its address, the way in), say it's ready
again with `colony ready`, with what changed.

Before a finished version of a product goes to the person's try, if it gained a part beside an older one that answers the
same question or keeps the same fact, have the product read once, whole, by someone fresh: A product reading, in
`fresh-eyes.md`. One reading covers every such part since the last. No such part, no reading.

Before calling it done, see whether finishing it shows something the vision needs that has no place on the roadmap, and give it one.

Before you start the next item, name anything in this one that came to light late, by luck or through someone else; if a
few minutes' change to how you check your work would have shown it at once, make that change now, and if nothing did,
change nothing.

Where only the person can judge, ask for their verdict in a form later work can be checked against (an approved
image, a graded set).

When a deliverable reaches a stage where it should be good, show it in the showcase: what it is and how to see or
try it, only when seeing it would tell them something about quality or direction, never for each small piece of a
spec. A deliverable worth their seeing: `colony show "title" --what "what it is" --try "how to see it" --link
URL-or-file --item R4`; their comment arrives as a note.
