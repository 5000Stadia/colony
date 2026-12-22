"""An item's running notes (R206): one file per roadmap item, shared by every helper that works on it.

The person's idea (Nov 28): any worker on a complex task gains from running notes that everyone invested in the work
reads and adds to; the notes should know what they are for. Each file's head says it: a line belongs when reading it
costs less than not knowing it.

- Colony starts the file as a helper of a tier in NOTED begins on an item (hand.py's start hook), and names it in the
  helper's brief where it can: on Claude Code by adding a line to the brief (PROVIDER: its PreToolUse updatedInput;
  checked live Nov 28), and in every brief colony itself hands to another program. Codex hides its brief from the
  hook, so its helpers learn the folder from their own instructions (providers' helper_body).
- They live in the project's .board/worknotes/, kept out of its commits even where a project commits its .board/.
- The lead reads them before a new round and condenses them as they grow (bench.py's tier text). When the item is
  done, colony asks it once, quietly, to look them over for the little that lasts, and to put that where it would be
  found (check()); the rest ends with the item, so the notes don't drift into the project's lasting files.
"""
from pathlib import Path

NOTED = ("routine", "step-up", "chores")        # the tiers that get them; rote's work is mechanical
FOLDER = Path(".board") / "worknotes"


def folder(root):
    return Path(root) / FOLDER


def path(root, item):
    return folder(root) / f"{item}.md"


def head(item, title=""):
    return (f"# Running notes: {item}" + (f", {title}" if title else "") + "\n\n"
            "Shared by everyone who works on this item: read them before you start, and add to them as you go.\n\n"
            "A line belongs here when reading it costs less than not knowing it: what someone starting cold would "
            "otherwise get wrong, or have to dig up again. So: decisions and why; what was ruled out, and on what "
            "evidence; the exact commands that check the work, with their last results (and any test that fails on "
            "the base too); traps in the code or the environment; what is still open. Not what the code, the commits "
            "or the item's roadmap file already say, and not the story of the steps. Shorthand, but exact where it "
            "matters: commands, paths, numbers, error text. Write a finding when you find it, not at the end.\n\n"
            "## Where it stands\n\n"
            "(Whoever finishes a round rewrites this: a few lines on the state of the work and what comes next.)\n\n"
            "## Entries\n\n"
            "(Add yours at the end, under a heading of its own: the date, your part, your task in a few words.)\n")


def _items(root):
    from . import board
    try:
        return board.items(board.roadmap(Path(root)))
    except Exception:
        return {}


def item_for(root, description, prompt):
    """The roadmap item a helper's start serves, as its job record will name it (jobs.item_of): the first of the
    roadmap's R-numbers in its description (a Codex task name, r211_review, counts), else the open item its brief names
    most; None where it names none. From the brief, only an open item: a brief about other projects' records names
    their R-numbers, and a finished item of this project's by the same number got notes nobody's work was on (Dec 6)."""
    from . import jobs
    known = _items(root)
    if not known:
        return None
    open_ = {k for k, v in known.items() if v.get("state") != "done"}
    return jobs.item_of(description, [], set(known)) or jobs.item_of("", jobs._named(prompt or ""), open_)


def ensure(root, item):
    """The item's notes file, started with its head if it isn't there yet."""
    from . import board
    p = path(root, item)
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        board.exclude_local(root, str(FOLDER) + "/")
        title = (_items(root).get(item) or {}).get("text") or ""
        p.write_text(head(item, title.split(" — ")[0].strip()[:100]))
    return p


def line(p, item):
    return (f"Running notes for {item}, shared by everyone who works on it: {p}. Unless this brief says otherwise, "
            "read them before you start and keep them as you go, in place of a notes file of your own, as their head "
            "says; name them in your report.")


def for_start(root, tier, description, prompt):
    """(the item, its notes file, the line for the brief) for a helper of a tier starting, or None: a tier without
    them, a start that names no item, or any doubt (a start is never held up for its notes)."""
    try:
        if tier not in NOTED or not (Path(root) / ".board").is_dir():
            return None
        item = item_for(root, description, prompt)
        if not item:
            return None
        p = ensure(root, item)
        return item, p, line(p, item)
    except Exception:
        return None


def brief_with(prompt, said):
    """The brief with its notes line at the end, once."""
    item, p, text = said
    return prompt if str(p) in (prompt or "") else (prompt or "").rstrip() + "\n\n" + text


CLOSED = ("{iid} is done. Its running notes ({p}, {n} lines) served the work, and most of them end with it. Before the "
          "next item, a quick look: a line carries over only if it will matter after this item and would not be found "
          "where someone would look, and then to where it would be found: a trap in the code, as a comment or a test "
          "beside it; a decision's why, in roadmap/{iid}.md; a trap in the environment that every task meets, in the "
          "project's instructions, the costliest place, read on every turn. Usually that is nothing, or a line or "
          "two. The file stays where it is, out of commits.")


def kept(p):
    """The lines its workers wrote: what stands under its head's two sections, less the head's own guidance."""
    try:
        text = Path(p).read_text()
    except OSError:
        return 0
    at = text.find("## Where it stands")
    return sum(1 for l in text[at if at >= 0 else 0:].splitlines()
               if l.strip() and not l.startswith("## ") and not l.startswith("(Whoever finishes")
               and not l.startswith("(Add yours"))


def check(root):
    """Called every few seconds per project (monitor): an item newly done whose running notes hold entries, its lead
    told once, quietly, to look them over for what lasts (the person's ask, Nov 28, with its risk: carried over
    wholesale, notes become drift)."""
    root = Path(root)
    if not folder(root).is_dir():
        return
    from . import board
    import json
    done = sorted(i for i, it in _items(root).items() if it["state"] == "done")
    state_path = folder(root) / ".closed.json"
    try:
        state = json.loads(state_path.read_text())
    except (OSError, ValueError):
        board.save_json(state_path, {"done": done, "told": {}})    # first look: what was done before isn't news
        return
    before, told = set(state.get("done", [])), state.get("told", {})
    if set(done) == before:
        return
    for iid in done:
        n = kept(path(root, iid)) if iid not in before and iid not in told else 0
        if n:
            board.add_note(root, {"item": iid}, CLOSED.format(iid=iid, p=path(root, iid), n=n), author="colony",
                           quiet=True, kind="worknotes")
            told[iid] = board.now()
    board.save_json(state_path, {"done": done, "told": told})
