"""Summarize the line (R255): when more replies wait in the player's line than the person wants to hear one by one, a
tap on Summarize has a fresh model write what they say, a few lines on the whole and then a part for each project, and
the player reads it as it reads a status report (R150), a section at a time. The replies it covered leave the line as
one clearing, with Clear's Undo; they stay in each chat and in History.

The writer is the status report's: one fresh, stateless call on colony's routine tier, handed the replies' words alone,
with no tools. Asked for again while it is written, the same replies are one summary; others are written beside it
(R362), and the player reads them in the order asked. Each is kept, with the brief it was given."""
import json
import secrets
import threading
import time
from pathlib import Path

from . import board

REPLY_CUT = 4000          # characters of one reply handed to the writer
ALL_CUT = 300_000         # characters of all the replies together (about 75,000 tokens)
STALE = 10 * 60           # a summary still writing after this (or begun by a board since restarted) is given up
KEPT = 30                 # summaries kept
ITEM_CUT = 600            # characters of what one roadmap item is, for the writer
ITEMS_CUT = 60_000        # characters of all the items together
STATES = {"todo": "not begun", "doing": "being built", "verify": "built, being checked", "done": "done"}

BRIEF = """You write a spoken summary for the person who runs these software projects. Below are the replies their \
projects' agents wrote that the person hasn't heard yet; they will listen to your summary instead of hearing each one.

Write for the ear, in plain English: no tables, code, file paths, commit ids or links, and no lists of more than a few \
items. Name things by what they are.

Begin with a section headed "## In short": three to six sentences on the whole: first what waits on the person (a \
decision, an answer, something to try), then what finished, then what is stuck or went wrong.

Then one section for each project, headed "## " and its name, in the order given: what it did, what it found, and what \
it asks of the person, said plainly if it waits on them. At most 120 words each; a project with nothing of note gets \
one sentence.

After each project's replies comes what the roadmap items they name are: each one's id, its state, its title and \
what it is for. The person knows an item by what it represents, not by its id and often not by its title. Never say \
an id, and say a title only where it plainly says what the item is: name each item by what it does or is for, in a \
few words that place it ("the change that lets a job be handed to someone else"), never its whole purpose or plan.

Say only what the replies say; the roadmap items are there to name things clearly, not to report on. Where a later \
reply changes an earlier one, the later one stands. Answer with the summary alone."""

_lock = threading.Lock()


def folder():
    return board.home() / "line-summaries"


def _path(sid):
    return folder() / f"{sid}.json"


def get(sid):
    if not sid or not sid.replace("-", "").isalnum():
        return None
    try:
        rec = json.loads(_path(sid).read_text())
    except (OSError, ValueError):
        return None
    if rec.get("state") == "writing" and (time.time() - rec.get("began", 0) > STALE or rec.get("pid") != _pid()):
        rec.update(state="failed", error="it took too long, or the board restarted while it was written")
    return rec


def _pid():
    import os
    return os.getpid()


def _save(rec):
    folder().mkdir(parents=True, exist_ok=True)
    tmp = _path(rec["id"]).with_suffix(".part")
    tmp.write_text(json.dumps(rec, ensure_ascii=False))
    tmp.replace(_path(rec["id"]))
    kept = sorted(folder().glob("*.json"), key=lambda p: p.stat().st_mtime)
    for old in kept[:-KEPT]:
        old.unlink(missing_ok=True)


def gather(plist, keys):
    """The replies asked for ({project key: [part keys]}), each project's together in the order first asked, each reply
    in the order said: (the writer's text, how many replies, the projects' names)."""
    projects, n = [], 0
    for p, ks in keys.items():
        try:
            root = plist[int(p)]
        except (ValueError, IndexError, TypeError):
            continue
        parts = sorted(board.line_text(root, [k for k in ks if isinstance(k, str)], spoken=False),
                       key=lambda x: (x["at"], x["k"]))
        replies = {}
        for x in parts:                                     # a reply is one turn's parts: s<turn time>-<place>
            replies.setdefault(x["k"][1:].rsplit("-", 1)[0], []).append(x)
        if replies:
            said = [(xs[0]["at"], "\n\n".join(x["text"] for x in xs))
                    for _, xs in sorted(replies.items(), key=lambda r: r[1][0]["at"])]
            projects.append((board.name_of(root), said, glossary(root, [t for _, t in said])))
            n += len(replies)
    total = sum(len(t) for _, rs, _ in projects for _, t in rs)
    cut = REPLY_CUT if total <= ALL_CUT else max(400, int(REPLY_CUT * ALL_CUT / max(total, 1)))
    room = ITEMS_CUT
    out = []
    for name, rs, its in projects:
        out.append(f"# {name} ({len(rs)} {'reply' if len(rs) == 1 else 'replies'})")
        for at, text in rs:
            out.append(f"[{_when(at)}]\n{_cut(text, cut)}")
        lines = []
        for line in its:
            if len(line) > room:
                break
            lines.append(line)
            room -= len(line)
        if lines:
            out.append(f"Roadmap items {name}'s replies name:\n" + "\n".join(lines))
    return "\n\n".join(out), n, [name for name, _, _ in projects]


def _cut(text, n):
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + " …"


def glossary(root, texts):
    """What the roadmap items these replies name are, one line each, the most named first: its id, its state, its title
    and its lead's statement of it, so the writer names each by what it is (the person, Dec 10: they know an item by
    what it represents). Items named in those lines come too, one step on, after them."""
    road = board.items(board.roadmap(root))
    named = {}
    for t in texts:
        for m in board.ITEM_REF.finditer(t):
            named[m[1]] = named.get(m[1], 0) + 1
    out, seen = [], set()

    def line(iid):
        it = road.get(iid)
        if it:
            what = board.roadmap_summary(root, it, {})
            title, state = board.lead_clause(it["text"], 120), STATES.get(it["state"], it["state"])
        else:                                        # gone from the plan; its details file may still say what it was
            from . import vision
            what = " ".join(vision.section(board.item_details(root, iid), "Summary")["text"].split())
            title, state = "", "no longer on the roadmap"
        if not what and not title:
            return None
        if title and what.startswith(title):                # a statement that opens with the title: said once
            what = what[len(title):].lstrip(" .:;—–-")
        said = f"{iid}, {state}: {title}" + (f". {_cut(what, ITEM_CUT)}" if what and what != title else "")
        return " ".join(said.split())

    for iid in sorted(named, key=lambda i: -named[i]):
        got = line(iid)
        if got:
            out.append(got)
            seen.add(iid)
    for iid in dict.fromkeys(m[1] for x in list(out) for m in board.ITEM_REF.finditer(x)):
        got = None if iid in seen else line(iid)
        if got:
            out.append(got)
            seen.add(iid)
    return out


def _when(at):
    try:
        return time.strftime("%a %-I:%M %p", time.localtime(board.iso_epoch(at)))
    except (TypeError, ValueError):
        return at


def start(plist, keys, writer=None, wait=False):
    """Begin a summary of the replies asked for, in the background: its record ({"id", "state", "n"}), or the one
    already being written of them; None where nothing asked for is in the line."""
    text, n, names = gather(plist, keys)
    if not n:
        return None
    with _lock:
        running = next((r for r in (get(p.stem) for p in folder().glob("*.json")) if r and r.get("state") == "writing"
                        and all(set(ks) <= set((r.get("keys") or {}).get(p, ())) for p, ks in keys.items())),
                       None) if folder().is_dir() else None
        if running:
            return running
        rec = {"id": "l" + time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2), "state": "writing",
               "began": time.time(), "at": board.now(), "pid": _pid(), "n": n, "projects": names, "keys": keys}
        _save(rec)

    def work():
        try:
            here = folder() / "runs" / rec["id"]
            here.mkdir(parents=True, exist_ok=True)
            brief = BRIEF + "\n\n" + text
            (here / "brief.txt").write_text(brief)
            said = (writer or write)(brief, here)
            words = (said.get("text") or "").strip()
            rec.update(state="done" if words and not said.get("error") else "failed", text=words,
                       error=said.get("error") or (None if words else "the writer gave nothing back"),
                       model=said.get("model"), family=said.get("family"), took=round(time.time() - rec["began"]))
        except Exception as err:                              # kept as failed, never a silent nothing
            rec.update(state="failed", error=f"{err.__class__.__name__}: {err}"[:300])
        _save(rec)
    t = threading.Thread(target=work, daemon=True)
    t.start()
    if wait:
        t.join()
    return rec


def write(brief, here):
    """PROVIDER: the status report's writer: one fresh, stateless call on colony's routine tier, handed the brief alone
    in an empty folder, with nothing to edit or run."""
    from . import providers, room
    p = providers.of(None)
    family = providers.key(p)
    model, effort = room.tier(family, "routine")
    try:
        said = p.consult(brief, model, effort or "medium", here)
    except NotImplementedError:
        return {"text": "", "error": f"{p.label} can't write a summary here", "model": model, "family": family}
    return dict(said, model=model, effort=effort, family=family)


def audio(rec):
    """A summary for the board's document player: its parts as sections, so ⏭ and ⏮ step through them."""
    from . import document_audio
    names = rec.get("projects") or []
    title = (f"Summary of {rec['n']} {'reply' if rec['n'] == 1 else 'replies'}{' from ' + names[0] if len(names) == 1 else ''}, "
             + time.strftime("%-I:%M %p", time.localtime(board.iso_epoch(rec["at"]))))
    return document_audio.ingest(f"# {title}\n\n{rec.get('text') or ''}", title)
