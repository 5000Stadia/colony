"""A draft the person changes where they read it (R378): a page of the Library names the markdown files that may be
changed from it, or an item of the clipboard does (R379), and one of those, opened from that page, is read a paragraph at a time, each to tap and change or
comment on. A save writes that one paragraph into the file; the agent hears of it as a note holding what stood there
and what stands there now. Any other file reached unpinned stays read-only (opener.page)."""
import hashlib
import html
import json
import os
import re
import tempfile
from pathlib import Path

from . import board, pins

META = re.compile(r"<meta\s+name=(['\"])colony-draft\1\s+content=(['\"])(.*?)\2\s*/?>", re.I)
MARKED = re.compile(r"\s*(>|#{1,6}(\s|$)|[-*+]\s|\d+[.)]\s|\||```|~~~|=+\s*$|-{3,}\s*$)")      # a line that is more than words
LIMIT = 40_000                             # characters a paragraph may be saved as
e = board.e


def named(root, page, path):
    """Whether this page, kept in the Library, or an open item of the clipboard ("clip"), names this markdown file as a
    draft to change from it."""
    if not page or path.suffix.lower() not in (".md", ".markdown") or not path.is_file():
        return False
    root = Path(root).resolve()
    if page == "clip":
        from . import clipboard
        return bool(clipboard.draft_of(root, path.relative_to(root).as_posix()))
    rel = page.relative_to(root).as_posix()
    if not any(p["kind"] != "url" and p["target"] == rel for p in pins.pins(root)):
        return False
    return any(pins.inside(root, page.parent.relative_to(root) / html.unescape(m[3])) == path
               for m in META.finditer(page.read_text(errors="replace")))


def parts(lines):
    """Where each paragraph, heading, list, table or fenced block starts and ends, as board.prose divides a document:
    at an empty line, one empty but for a quote's mark included. Front matter is no part."""
    out, start, fence, first = [], None, "", 0
    if lines and lines[0].strip() == "---":
        first = next((k + 1 for k, l in enumerate(lines[1:60], 1) if l.strip() in ("---", "...")), 0)
    for k in range(first, len(lines)):
        line = lines[k].strip()
        if not fence and line in ("", ">"):
            if start is not None:
                out.append((start, k))
            start = None
            continue
        start = k if start is None else start
        if fence:
            fence = "" if line.startswith(fence) else fence
        elif line.startswith(("```", "~~~")):
            fence = line[:3]
    if start is not None:
        out.append((start, len(lines)))
    return out


def mark(raw):
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def words(raw):
    """A part as it is edited: without a quote's marks, and a paragraph's lines, wrapped in the file, as one."""
    lines = raw.split("\n")
    if all(l.lstrip().startswith(">") for l in lines):
        lines = [re.sub(r"^\s*> ?", "", l) for l in lines]
    if not any(MARKED.match(l) or l.endswith(("  ", "\\")) for l in lines):
        lines = [" ".join(l.strip() for l in lines)]
    return "\n".join(lines)


def source(text, was):
    """What the person wrote, as the file holds it: a quote stays one."""
    lines = text.strip("\n").split("\n")
    if all(l.lstrip().startswith(">") for l in was.split("\n")):
        lines = [("> " + l).rstrip() for l in lines]
    return "\n".join(lines)


def read(path):
    """A file's text with plain line ends, and whether its own are Windows'."""
    with open(path, encoding="utf-8", newline="") as fh:
        text = fh.read()
    return text.replace("\r\n", "\n"), "\r\n" in text


def _write(path, text, windows):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text.replace("\n", "\r\n") if windows else text)
        os.chmod(tmp, path.stat().st_mode & 0o7777)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def save(root, path, at, was, text, *, back=False, low=True):
    """Write one part: the one numbered `at`, or the only one, that still reads as it did when it was opened (`was`,
    its mark). None if the file no longer holds it, and then nothing is written. back: the text is the file's own, put
    back by Undo. Returns the part as it was and as it is."""
    with board.board_lock("draft"):
        full, windows = read(path)
        lines = full.split("\n")
        here = [(n, a, b) for n, (a, b) in enumerate(parts(lines)) if mark("\n".join(lines[a:b])) == was]
        got = next((x for x in here if x[0] == at), here[0] if len(here) == 1 else None)
        if not got:
            return None
        _, a, b = got
        old = "\n".join(lines[a:b])
        new = text if back else source(text, old)
        if words(new) == words(old):
            return old, old
        _write(path, "\n".join([*lines[:a], *new.split("\n"), *lines[b:]]), windows)
    rel = path.relative_to(Path(root).resolve()).as_posix()
    said = (f"On {rel}, the person put back a paragraph they had just changed on the board; it reads again:\n{words(new)}" if back else
            f"The person changed a paragraph of {rel} on the board. The file already holds it.\nIt was:\n{words(old)}\n\nIt is now:\n{words(new)}")
    board.add_note(root, {"file": rel, "part": mark(new), "did": "back" if back else "change"}, said, author="person", low=low)
    return old, new


def comment(root, path, was, text, *, seen="", low=True):
    """What the person says about one part, with the words it is on: the file's own, or, where the part has changed
    since they opened it, the words their page showed (`seen`)."""
    full, _ = read(path)
    lines = full.split("\n")
    on = next((r for r in ("\n".join(lines[a:b]) for a, b in parts(lines)) if mark(r) == was), "")
    rel = path.relative_to(Path(root).resolve()).as_posix()
    quote = re.sub(r"\s+", " ", words(on) if on else seen).strip()
    quote = quote if len(quote) <= 300 else quote[:300].rsplit(" ", 1)[0] + "…"
    board.add_note(root, {"file": rel, "part": was, "did": "comment", "said": text},
                   f"On {rel}" + (f", at “{quote}”" if quote else ", at a paragraph")
                   + ("" if on else " (it read so when they opened it, and has changed since)" if quote else " since changed")
                   + f":\n{text}", author="person", low=low)


def act(root, key, path, form, text):
    """What was tapped on one part: its words changed, a change put back, or a comment on it. The part as it now reads,
    made again from the file, and what stood there for Undo; None if a change came too late."""
    at, was, low = int(form["at"]) if form.get("at", "").isdigit() else 0, form.get("was", ""), form.get("now") != "1"
    if form.get("what") == "comment":
        comment(root, path, was, text.strip(), seen=form.get("seen", ""), low=low)
        old, new = None, was
    else:
        got = save(root, path, at, was, text, back=form.get("what") == "back", low=low)
        if not got:
            return None
        old, new = got[0] if got[0] != got[1] and form.get("what") != "back" else None, mark(got[1])
    lines, rel = read(path)[0].split("\n"), path.relative_to(Path(root).resolve()).as_posix()
    here = [(n, r) for n, r in enumerate("\n".join(lines[a:b]) for a, b in parts(lines)) if mark(r) == new]
    n, raw = next((x for x in here if x[0] == at), here[0] if here else (0, None))
    return {"html": part_html(n, raw, key, root, path.parent, _said(root, rel).get(new, ())) if here else None, "raw": old}


def _said(root, rel):
    """What the person did here that the agent hasn't acted on yet, by the part it is on."""
    out = {}
    for n in board.notes(root):
        a = n["anchor"] or {}
        if a.get("file") != rel or not a.get("part") or n["addressed_at"] or a.get("did") == "back":
            continue
        state = "the agent has it" if n["delivered_at"] else "the agent sees it on its next turn" if n.get("low") else "sent to the agent now"
        out.setdefault(a["part"], []).append((("You changed this" if a["did"] == "change" else "You") + ": " + state, a.get("said", "")))
    return out


def part_html(n, raw, key, root, here, said=()):
    from . import opener
    return (f"<section class='dpart' data-n='{n}' data-was='{mark(raw)}' data-words='{e(words(raw))}'>"
            # a line first: a part opening with a rule is not the document's front matter
            f"<div class='dtext' tabindex='0' role='button' aria-expanded='false'>{opener.doc_html(chr(10) + raw, key, root, here)}</div>"
            + "".join(f"<p class='dsaid'><small>{e(who)}</small>{e(text)}</p>" for who, text in said) + "</section>")


def body(root, key, path, page):
    """The draft, each part to tap, and what stands ready to write it."""
    full, _ = read(path)
    lines, rel = full.split("\n"), path.relative_to(Path(root).resolve()).as_posix()
    said = _said(root, rel)
    made = [(n, "\n".join(lines[a:b])) for n, (a, b) in enumerate(parts(lines))]
    out = "".join(part_html(n, raw, key, root, path.parent, said.pop(mark(raw), ())) for n, raw in made)
    loose = "".join(f"<p class='dsaid'><small>{e(who)}</small>{e(text)}</p>" for rows in said.values() for who, text in rows if text)
    about = {"p": str(key), "f": rel, "from": page if page == "clip" else page.relative_to(Path(root).resolve()).as_posix()}
    return (f"<div class='draft' data-about='{e(json.dumps(about))}'><p class='dhint'>Tap a paragraph to change its words or comment on it.</p>"
            + (f"<div class='dloose'>{loose}</div>" if loose else "") + out + f"</div><script>{SCRIPT}</script>")


SCRIPT = r"""
(() => {
  const D = document.currentScript ? document.currentScript.previousElementSibling : document.querySelector('.draft');
  if (!D || D.dataset.on) return;
  D.dataset.on = '1';
  const about = JSON.parse(D.dataset.about), el = (t, p, ...x) => { const n = Object.assign(document.createElement(t), p || {}); n.append(...x.filter(Boolean)); return n; };
  // what is typed outlives a reload of the page, until it is saved or cancelled
  const slot = (part, what) => 'draft:' + [about.p, about.f, part.dataset.was, what].join(':');
  const keep = (k, v) => { try { v == null ? sessionStorage.removeItem(k) : sessionStorage.setItem(k, v); } catch (err) {} };
  const kept = (k) => { try { return sessionStorage.getItem(k); } catch (err) { return null; } };
  const post = async (fields) => { try { return await fetch('/open/draft', {method: 'POST', body: new URLSearchParams({...about, ...fields})}); } catch (err) { return null; } };
  const shut = (part) => { part.querySelector('.dbox')?.remove(); part.classList.remove('on'); part.querySelector('.dtext').setAttribute('aria-expanded', 'false'); };
  function box(part, ...x) {
    D.querySelectorAll('.dpart.on').forEach((o) => { if (o !== part) shut(o); });
    shut(part); part.classList.add('on'); part.querySelector('.dtext').setAttribute('aria-expanded', 'true');
    const b = el('div', {className: 'dbox'}, ...x); part.querySelector('.dtext').after(b); return b;
  }
  const button = (text, onclick, className = '') => el('button', {type: 'button', textContent: text, onclick, className});
  const row = (...x) => el('div', {className: 'drow'}, ...x);
  function pick(part) { box(part, row(button('Change the words', () => write(part, 'change'), 'p'), button('Comment', () => write(part, 'comment')), button('Close', () => shut(part), 'quiet'))); }
  function write(part, what, given) {
    const k = slot(part, what), t = el('textarea', {value: given ?? kept(k) ?? (what === 'change' ? part.dataset.words : '')}), fault = el('p', {className: 'dfault', role: 'alert'});
    t.setAttribute('aria-label', what === 'change' ? 'The words of this paragraph' : 'Your comment on this paragraph');
    const fit = () => { t.style.height = 'auto'; t.style.height = Math.min(t.scrollHeight + 4, innerHeight * .6) + 'px'; };
    t.oninput = () => { keep(k, t.value); fit(); };
    const go = async (now) => {
      const text = t.value.trim();
      if (!text) { fault.textContent = what === 'change' ? 'It can’t be left empty. To have it taken out, say so in a comment.' : 'Write your comment first.'; return t.focus(); }
      if (what === 'change' && text === part.dataset.words.trim()) { keep(k); return shut(part); }
      b.querySelectorAll('button').forEach((x) => x.disabled = true);
      const r = await post({at: part.dataset.n, was: part.dataset.was, what, text, now: now ? '1' : '', ...(what === 'comment' ? {seen: part.dataset.words} : {})});
      b.querySelectorAll('button').forEach((x) => x.disabled = false);
      if (r && r.ok) { keep(k); return put(part, await r.json()); }
      fault.replaceChildren(r && r.status === 409 ? 'This paragraph was changed while you had it open, so nothing was saved. Your words are still here. ' : 'That didn’t save. Your words are still here; try again.');
      if (r && r.status === 409) fault.append(row(button('Send them as a comment', () => write(part, 'comment', text), 'p'), button('See the new version', () => location.reload())));
    };
    const b = box(part, t, row(button('Save', () => go(false), 'p'), button('Save and tell it now', () => go(true)), button('Cancel', () => { keep(k); shut(part); }, 'quiet')), fault);
    fit(); t.focus({preventScroll: true}); t.setSelectionRange(t.value.length, t.value.length); b.scrollIntoView({block: 'nearest'});
  }
  // the part as the board made it from the file, in place of the one tapped; a change offers its Undo until the page is left
  function put(part, got) {
    if (!got.html) { shut(part); return part.append(el('p', {className: 'dsaid', textContent: 'Your comment is with the agent.'})); }
    const n = el('div'); n.innerHTML = got.html; const fresh = n.firstElementChild; part.replaceWith(fresh);
    if (got.raw == null) return;
    const note = fresh.querySelector('.dsaid') || fresh.appendChild(el('p', {className: 'dsaid'}));
    const undo = button('Undo', async () => {
      undo.disabled = true;
      const r = await post({at: fresh.dataset.n, was: fresh.dataset.was, what: 'back', text: got.raw});
      if (r && r.ok) return put(fresh, await r.json());
      undo.disabled = false; undo.textContent = r && r.status === 409 ? 'Changed since, so it can’t be undone here' : 'That didn’t undo. Try again';
    }, 'quiet');
    note.append(undo);
  }
  const tap = (ev) => {
    const text = ev.target.closest('.dtext'); if (!text || ev.target.closest('a, button, summary')) return;
    if (ev.type === 'keydown') { if (ev.key !== 'Enter' && ev.key !== ' ') return; ev.preventDefault(); }
    else if (String(getSelection())) return;                       // words being selected, to copy
    const part = text.parentElement; part.classList.contains('on') ? (part.querySelector('textarea') || shut(part)) : pick(part);
  };
  D.addEventListener('click', tap); D.addEventListener('keydown', tap);
})();
"""
