"""The Clipboard: its store, each act and what the agent hears of it, what a compaction carries, the page it was before."""
import contextlib
import io
import json
import os
import re
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from colony import board, cli, clipboard, console, context, drafts, opener, pins, signin, tokens
from colony.codex_transfer import atomic_json

PAGE = """<!doctype html><title>Clipboard</title>
<meta name="colony-draft" content="../work/letter.md">
<script type="application/json" id="list">
%s
</script><main></main>
"""


class ClipboardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "plants"
        (self.root / ".board").mkdir(parents=True)
        (self.root / "work").mkdir()
        (self.root / "work" / "letter.md").write_text("# Letter\n\nDear all.\n")
        (self.root / "ROADMAP.md").write_text("# Roadmap\n")
        env = patch.dict(os.environ, COLONY_BOARD_HOME=str(Path(self.tmp.name) / "home"), COLONY_PROJECT=str(self.root),
                         COLONY_CONSOLE=console.session_name(self.root))
        env.start(); self.addCleanup(env.stop)
        for module, name in ((signin, "request_check"), (tokens, "update")):
            held = patch.object(module, name); held.start(); self.addCleanup(held.stop)
        board.save_registry({"projects": [str(self.root)], "settings": {"provider": "codex", "messaging": False}})

    def notes(self):
        return board.notes(self.root)

    def last(self):
        return self.notes()[-1]

    def new(self, title="Water the beds", line="Twice a week.", **kw):
        return clipboard.add(self.root, title, line, by="agent", **kw)["id"]

    def item(self, ident="C1"):
        return clipboard.item(self.root, ident)

    def ask(self, ident="C1", question="Water them daily?"):
        return board.add_gate(self.root, question, link=f"clip:{ident}")["id"]

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["clip", *args])
        return code, out.getvalue(), err.getvalue()

    # ------------------------------------------------ the store

    def test_nothing_there_reads_as_empty_and_an_id_is_never_used_again(self):
        self.assertEqual(clipboard.load(self.root), {"version": 1, "next": 1, "note": "", "items": [], "closed": []})
        self.assertFalse((self.root / ".board" / "clipboard.json").exists(), "reading writes nothing")
        self.assertFalse(clipboard.has(self.root))
        self.assertEqual(self.new(), "C1")
        clipboard.off(self.root, "C1", "Done.")
        self.assertEqual(self.new(), "C2")
        self.assertEqual([i["id"] for i in clipboard.closed(self.root)], ["C1"])
        self.assertEqual(self.notes(), [], "what the agent does is not told to it")

    def test_a_damaged_store_says_so_and_is_never_written_over(self):
        path = self.root / ".board" / "clipboard.json"
        for bad in ('{"version": 1, "items": [', '[]', '{"version": 2, "next": 1, "items": [], "closed": []}',
                    '{"version": 1, "next": 1, "items": [{"id": "C1"}], "closed": []}'):
            path.write_text(bad)
            for do in (lambda: clipboard.load(self.root), lambda: self.new(), lambda: clipboard.act(self.root, "C1", "hide"),
                       lambda: clipboard.closed(self.root), lambda: clipboard.carry(self.root)):
                with self.assertRaisesRegex(ValueError, "can't be read, and nothing was changed"):
                    do()
            self.assertEqual(path.read_text(), bad)
            self.assertTrue(clipboard.has(self.root), "its place still shows, to say what is wrong")
            self.assertIsNone(board.card_link(self.root, "clip:C1"), "and no card or file page falls over it")
            self.assertIsNone(opener.from_page(self.root, "gone.html"))
        self.assertEqual(self.cli("show")[0], 2)

    def test_two_writers_at_once_lose_nothing(self):
        threads = [threading.Thread(target=lambda n=n: [self.new(f"Item {n}-{k}") for k in range(8)]) for n in range(6)]
        [t.start() for t in threads]; [t.join() for t in threads]
        items = clipboard.load(self.root)["items"]
        self.assertEqual((len(items), len({i["id"] for i in items}), len({i["title"] for i in items})), (48, 48, 48))

    # ------------------------------------------------ the person's acts

    def test_what_the_person_adds_stands_first_and_is_told_once(self):
        self.new()
        i = clipboard.add(self.root, "  Shade\nfor the ferns ", "They burn.", by="person", direction="Cheap.")
        self.assertEqual((i["id"], i["title"], clipboard.load(self.root)["items"][0]["id"]), ("C2", "Shade for the ferns", "C2"))
        note = self.last()
        self.assertEqual((note["author"], note["low"], note["anchor"]), ("person", True, {"clip": "C2"}))
        self.assertIn("C2 to the clipboard: Shade for the ferns\nThey burn.\nTheir direction: Cheap.", note["text"])
        clipboard.add(self.root, "Now", by="person", tell="now")
        self.assertFalse(self.last().get("low"))
        before = len(self.notes())
        clipboard.add(self.root, "Quiet", by="person", tell=False)
        self.assertEqual(len(self.notes()), before)
        made = clipboard.add_many(self.root, [{"title": "A", "line": "a", "later": False}, {"title": "B", "later": True}], by="person")
        self.assertEqual([i["id"] for i in clipboard.load(self.root)["items"][:2]], [i["id"] for i in made])
        self.assertEqual(len(self.notes()), before + 1, "one note for all")
        self.assertIn("C5: A\n- C6 (an idea, for later): B", self.last()["text"])
        with self.assertRaises(ValueError):
            clipboard.add_many(self.root, [{"title": "Fine"}, {"title": " "}], by="person")
        self.assertEqual(len(clipboard.load(self.root)["items"]), 6, "all or none")

    def test_each_act_is_in_the_store_at_once_and_told_with_what_it_changed(self):
        self.new()
        act = lambda *a, **k: clipboard.act(self.root, "C1", *a, **k)
        act("comment", "Less in winter.")
        self.assertEqual({k: self.item()["comments"][-1][k] for k in ("by", "text")}, {"by": "person", "text": "Less in winter."})
        self.assertEqual(self.last()["text"], 'On the clipboard, C1 "Water the beds": the person said:\nLess in winter.')
        self.assertTrue(self.last()["low"])
        act("comment", "Today!", now=True)
        self.assertFalse(self.last().get("low"))
        act("direction", "Rain first")
        act("direction", "Rain only")
        self.assertIn("It was: Rain first\nIt is now: Rain only", self.last()["text"])
        act("direction", "")
        self.assertNotIn("direction", self.item())
        self.assertIn("It is now: (none)", self.last()["text"])
        act("edit", title="Water the pots", line="Weekly.")
        self.assertEqual((self.item()["title"], self.item()["line"]), ("Water the pots", "Weekly."))
        self.assertIn("They were: Water the beds\nTwice a week.\nThey are now: Water the pots\nWeekly.", self.last()["text"])
        self.assertTrue(self.item()["comments"][-1]["edit"])
        act("edit", line="")
        self.assertEqual((self.item()["title"], self.item()["line"]), ("Water the pots", ""), "a title not given stays")
        act("later")
        self.assertTrue(self.item()["later"])
        self.assertIn("put it off", self.last()["text"])
        act("open")
        self.assertNotIn("later", self.item())
        self.assertIn("opened this idea", self.last()["text"])
        count = len(self.notes())
        act("hide")
        self.assertTrue(self.item()["hidden"])
        act("show")
        self.assertNotIn("hidden", self.item())
        act("open"); act("direction", "")
        self.assertEqual(len(self.notes()), count, "hiding is quiet, and so is what changed nothing")
        act("archive", "Dug up.")
        self.assertIsNone(self.item())
        [gone] = clipboard.closed(self.root)
        self.assertEqual((gone["closed"]["by"], gone["closed"]["why"]), ("person", "Dug up."))
        self.assertIn("they took it off the clipboard:\nDug up.", self.last()["text"])
        with self.assertRaisesRegex(ValueError, "C1 is in the Archive"):
            act("comment", "Wait")
        act("back")
        self.assertNotIn("closed", self.item())
        self.assertIn("brought it back", self.last()["text"])

    def test_what_cannot_be_done_is_refused_in_a_sentence_and_changes_nothing(self):
        self.new()
        path = self.root / ".board" / "clipboard.json"
        before = path.read_text()
        for what, kw in (("comment", {"text": " "}), ("comment", {"text": "x" * 8001}), ("direction", {"text": "x" * 601}),
                         ("edit", {"title": ""}), ("edit", {"title": "x" * 201}), ("edit", {"title": "Fine", "line": "x" * 1001}),
                         ("answer", {"text": ""}), ("burn", {}), ("back", {})):
            with self.assertRaises(ValueError, msg=(what, kw)):
                clipboard.act(self.root, "C1", what, **kw)
        with self.assertRaisesRegex(ValueError, "C9 isn't on the clipboard"):
            clipboard.act(self.root, "C9", "comment", "x")
        for kw in ({"link": "../out.md"}, {"where": "nowhere.md"}, {"open": "Read"}, {"link": "ROADMAP.md", "draft": True, "title": ""}):
            with self.assertRaises(ValueError, msg=kw):
                clipboard.change(self.root, "C1", **kw)
        self.assertEqual((path.read_text(), self.notes()), (before, []))

    def test_groups_put_a_question_first_whatever_else_an_item_is(self):
        for kw in ({}, {"help": True}, {"later": True}, {}, {"later": True, "help": "A photo"}):
            self.new(**kw)
        clipboard.act(self.root, "C4", "hide")
        self.ask("C4")
        clipboard.act(self.root, "C1", "hide")
        got = clipboard.groups(clipboard.load(self.root))
        self.assertEqual({k: [i["id"] for i in v] for k, v in got.items()},
                         {"ask": ["C4"], "help": ["C2"], "open": [], "later": ["C3", "C5"], "hidden": ["C1"]})
        self.assertEqual(list(got), ["ask", "help", "open", "later", "hidden"])

    # ------------------------------------------------ questions

    def test_an_answer_in_the_inbox_becomes_their_comment_and_undo_asks_again(self):
        self.new()
        gate = self.ask()
        self.assertEqual(self.item()["asked"], gate)
        board.answer_gate(self.root, gate, "Yes", comment="Not on Sundays.")
        for _ in range(2):                             # read again, and saved by a change of the agent's: still once
            i = self.item()
            self.assertNotIn("asked", i)
            self.assertEqual([c["text"] for c in i["comments"] if c["by"] == "person"], ["Yes\nNot on Sundays."])
            clipboard.say(self.root, "C1", "Daily then.")
        board.take_back_answer(self.root, gate, "Yes")
        self.assertEqual((self.item()["asked"], [c["by"] for c in self.item()["comments"]]), (gate, ["agent", "agent"]))
        board.clear_gate(self.root, gate)
        self.assertNotIn("asked", self.item())
        self.assertNotIn("person", [c["by"] for c in self.item()["comments"]], "cleared is no answer")
        other = self.ask()
        board.withdraw_gate(self.root, other, "Moot.")
        self.assertNotIn("asked", self.item())

    def test_an_answer_on_the_item_is_the_gates_and_one_too_late_is_kept(self):
        self.new()
        gate = self.ask()
        i = clipboard.act(self.root, "C1", "answer", "Yes, daily", now=True)
        self.assertNotIn("asked", i)
        self.assertEqual(i["comments"][-1]["text"], "Yes, daily")
        got = next(g for g in board.gates(self.root) if g["id"] == gate)
        self.assertEqual((got["answer"], got["answered_by"]), ("Yes, daily", "person"))
        self.assertEqual(len(self.notes()), 1, "told once, as the answer")
        self.assertFalse(self.last().get("low"))
        self.ask()
        real = board.answer_gate
        def late(root, ident, *a, **k):
            board.withdraw_gate(root, ident, "Moot.")
            return real(root, ident, *a, **k)
        with patch.object(board, "answer_gate", late):
            i = clipboard.act(self.root, "C1", "answer", "No")
        self.assertEqual((i["comments"][-1]["text"], "asked" in i), ("No", False))
        self.assertIn("no longer open:\nNo", self.last()["text"])

    def test_taking_an_item_off_takes_its_question_with_it(self):
        self.new(); self.new()
        first, second = self.ask("C1"), self.ask("C2")
        clipboard.act(self.root, "C1", "archive")
        clipboard.off(self.root, "C2", "Built.")
        self.assertEqual({g["id"]: g["answered_by"] for g in board.gates(self.root)}, {first: "agent", second: "agent"})

    def test_a_card_opens_the_item_and_its_link_is_given_by_id_or_name(self):
        self.new()
        self.assertEqual(board.link_given(self.root, "clip:C1"), "clip:C1")
        self.assertEqual(board.link_given(self.root, "Clipboard#c1"), "clip:C1")
        for none in ("clip:C9", "Clipboard#C9"):
            with self.assertRaises(ValueError):
                board.link_given(self.root, none)
        self.assertEqual(board.card_link(self.root, "clip:C1"), ("clip", {"id": "C1", "title": "Water the beds", "place": "C1"}))
        self.assertEqual(board.clip_address(self.root, "C1"), "/?n=plants&view=workspace#C1")
        self.assertIn("C1 on the Clipboard", board.opens_line(self.root, "clip:C1"))
        self.ask()
        [group] = board.moments(self.root)
        card = board.moment_html(0, self.root, group, "/inbox")
        self.assertIn("<a class='askedat' href='/?n=plants&amp;view=workspace#C1'>Water them daily?</a>", card)
        self.assertRegex(card, r"<a class='go' href='/\?n=plants&amp;view=workspace#C1'>")

    # ------------------------------------------------ what a compaction carries

    def test_the_carry_puts_what_needs_the_person_first_with_their_direction(self):
        self.assertEqual(clipboard.carry(self.root), "")
        self.new("Help", help="a photo of the bed", where="work/letter.md")
        self.new("Plain", direction="Cheap\nand quick", link="work/letter.md")
        self.new("Asked")
        self.new("Idea", later=True)
        self.ask("C3")
        clipboard.act(self.root, "C2", "comment", "And?")
        clipboard.act(self.root, "C2", "hide")
        for n, group in enumerate(["Beds"] * 2 + ["Tools"] * 3 + [""]):
            pins.add(self.root, "ROADMAP.md", f"P{n}", group=group)
        self.assertEqual(clipboard.carry(self.root), """\
Your Clipboard, shared with the person (colony clip read ID for one whole; open a file only when the work needs it):
C3 Asked (needs the person)
C2 Plain (their comment unanswered; hidden from them) > work/letter.md
  Their direction: Cheap and quick
C1 Help (they could help: a photo of the bed) > work/letter.md
Ideas: 1 (colony clip show --ideas). Library: Tools 3, Beds 2 (colony pins HEADING).""")
        clipboard.say(self.root, "C2", "Soon.")
        self.assertNotIn("unanswered", clipboard.carry(self.root))
        for ident in ("C1", "C2", "C3"):
            clipboard.off(self.root, ident)
        self.assertEqual(clipboard.carry(self.root), "Ideas: 1 (colony clip show --ideas). Library: Tools 3, Beds 2 (colony pins HEADING).")

    def test_the_carry_keeps_its_budget_and_names_what_is_left_out(self):
        for n in range(40):
            self.new(f"{n} " + "é" * 60, direction="ж" * 300)
        for n in range(12):
            pins.add(self.root, "ROADMAP.md", f"P{n}", group=f"Heading {n} " + "ü" * 80)
        self.ask("C40")
        for limit in (1400, 700, 300, 60, 10):
            got = clipboard.carry(self.root, limit)
            self.assertLessEqual(len(got.encode()), limit)
        got = clipboard.carry(self.root)
        self.assertTrue(got.splitlines()[1].startswith("C40 39 "), "the question first")
        shown = re.findall(r"^(C\d+) \d+ é{60}", got, re.M)
        self.assertTrue(shown)
        self.assertEqual(got.count("  Their direction: " + "ж" * 199 + "…"), len(shown))
        self.assertIn(f"\n{40 - len(shown)} more: C", got)
        self.assertIn("4 more (colony pins HEADING)", got)

    def restoring(self):
        path = self.root / "rollout.jsonl"
        path.touch()
        atomic_json(context.file(self.root, "context-session.json"), dict(provider="codex", id="exact-id", path=str(path)))
        context._cache.clear()
        self.payload = dict(session_id="exact-id", transcript_path=str(path), hook_event_name="PreCompact", cwd=str(self.root))

        def event(kind, payload):
            with path.open("a") as fh:
                fh.write(json.dumps(dict(type=kind, payload=payload)) + "\n")

        def say(role, text):
            event("response_item", dict(type="message", role=role, content=[dict(type="input_text", text=text)]))
            if role == "assistant":
                event("event_msg", dict(type="item_completed", item=dict(type="AgentMessage", phase="final_answer", content=[dict(type="Text", text=text)])))
        say("user", "The request. " + "r" * 2_000)
        say("assistant", "The answer. " + "a" * 2_500)
        event("event_msg", dict(type="token_count", info=dict(last_token_usage=dict(total_tokens=170_000), total_token_usage=dict(total_tokens=900_000), model_context_window=200_000)))
        return event

    def restored(self, event, between=lambda: None):
        context.before_compact(self.root, "codex", self.payload)
        between()
        event("compacted", dict(message="A native summary."))
        return context.on_prompt(self.root, "codex", dict(self.payload, hook_event_name="UserPromptSubmit"))

    def test_a_restoration_hands_the_clipboard_back_as_it_is_then(self):
        event = self.restoring()
        self.new("Water the beds", direction="Rain first")
        told = context.close_topic(self.root, "The hoses are bought.")
        self.assertNotIn("Before ending this reply", told, "the list says what is open")
        self.assertTrue(context.read(context.file(self.root))["job"]["has_open"])
        context.close_topic(self.root, open_text="The pump: which size? " + "p" * 2_400)
        text = self.restored(event, lambda: [self.new(f"Added since {n} " + "s" * 90, direction="d" * 200) for n in range(12)])
        self.assertLess(text.index("The pump: which size?"), text.index("Your Clipboard, shared"))
        self.assertLess(text.index("Your Clipboard, shared"), text.index("verbatim historical text"))
        self.assertIn("C1 Water the beds\n  Their direction: Rain first", text)
        self.assertIn("The answer.", text)
        self.assertLessEqual(len(text.encode()), context.OUTPUT_BUDGET)
        self.assertNotIn("Water the beds", context.file(self.root).read_text(), "never stored with the topics")

    def test_a_clipboard_that_cannot_be_read_never_holds_a_restoration_up(self):
        event = self.restoring()
        (self.root / ".board" / "clipboard.json").write_text("{")
        context.close_topic(self.root, "The hoses are bought.")
        text = self.restored(event)
        self.assertIn("The hoses are bought.", text)
        self.assertIn("could not be read", text)

    def test_a_project_without_one_is_asked_for_its_open_topics_as_before(self):
        self.restoring()
        self.assertIn("Before ending this reply", context.close_topic(self.root, "The hoses are bought."))
        self.new("Only an idea", later=True)
        self.assertIn("Before ending this reply", context.close_topic(self.root, "The pots too."))

    # ------------------------------------------------ the page it was before

    def old_page(self):
        gate = {}
        page = self.root / ".board" / "list.html"
        page.write_text(PAGE % "{}")
        pin = pins.add(self.root, ".board/list.html", "Clipboard")
        gate = board.add_gate(self.root, "Send it?", link=f"pin:{pin['id']}#C3")["id"]
        page.write_text(PAGE % json.dumps({
            "updated": "x", "agent": "Plants", "next": "C7", "note": "Two wait.", "items": [
                {"id": "C3", "title": "The letter", "line": "Read it.", "help": True, "hidden": False, "link": "../work/letter.md",
                 "open": "Read", "draft": True, "asked": gate, "comments": [{"by": "you", "day": "Dec 3", "text": "Warmer"},
                                                                          {"by": "Plants", "day": "Dec 4", "text": "Done"}]},
                {"id": "C5", "title": "An idea", "line": "", "later": True, "where": "../gone.md", "comments": []}],
            "deleted": [{"id": "C4", "title": "Old", "line": "", "comments": []}]}).replace("</", "<\\/"))
        return pin, gate

    def server(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def serve(self):
        base = self.server()
        class Stay(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a): return None
        def get(path):
            try:
                with urllib.request.build_opener(Stay).open(base + path) as r:
                    return r.status, "", r.read().decode()
            except urllib.error.HTTPError as err:
                return err.code, err.headers.get("Location"), ""
        return get

    def test_the_old_page_is_taken_over_once_and_its_links_go_on_working(self):
        pin, gate = self.old_page()
        board.add_note(self.root, {"page": ".board/list.html"}, "Hide [C3]", author="page")
        with self.assertRaisesRegex(ValueError, "take it in there first"):
            clipboard.takeover(self.root, ".board/list.html")
        board.append(self.root, "notes.jsonl", {"type": "addressed", "of": self.last()["id"], "at": board.now(), "text": "ok"})
        code, out, _ = self.cli("takeover", ".board/list.html")
        self.assertEqual(code, 0)
        self.assertIn("C5: ../gone.md", out)
        d = clipboard.load(self.root)
        self.assertEqual((d["next"], d["note"], d["from"]), (7, "Two wait.", ".board/list.html"))
        letter, idea = d["items"]
        self.assertEqual((letter["link"], letter["open"], letter["draft"], letter["asked"]), ("work/letter.md", "Read", True, gate))
        self.assertEqual(letter["comments"], [{"by": "person", "day": "Dec 3", "text": "Warmer"}, {"by": "agent", "day": "Dec 4", "text": "Done"}])
        self.assertTrue(idea["later"])
        self.assertEqual([(i["id"], i["closed"]["by"]) for i in clipboard.closed(self.root)], [("C4", "person")])
        self.assertTrue((self.root / ".board/list.html").exists())
        self.assertIn("archived", pins.get(self.root, pin["id"]))
        self.assertEqual(self.cli("takeover", ".board/list.html")[0], 2, "once")
        # the question asked with the page's address opens the item, and is answered on it
        self.assertEqual(board.card_link(self.root, f"pin:{pin['id']}#C3"), ("clip", {"id": "C3", "title": "The letter", "place": "C3"}))
        get = self.serve()
        for old in ("/open?n=plants&f=.board/list.html", f"/open/{board.ident(self.root)}/.board/list.html"):
            self.assertEqual(get(old)[:2], (303, "/?n=plants&view=workspace"), "the browser keeps #C3")
        for came in ("clip", ".board/list.html"):
            status, _, page = get(f"/open?n=plants&f=work/letter.md&from={came}")
            self.assertEqual(status, 200)
            self.assertIn("class='dpart'", page)
            self.assertIn("href='/?n=plants&amp;view=workspace#C3'>‹ Back to Clipboard", page)
        clipboard.act(self.root, "C3", "answer", "Yes")
        self.assertEqual(next(g for g in board.gates(self.root) if g["id"] == gate)["answer"], "Yes")

    def test_a_draft_is_changed_from_the_clipboard_only_while_an_open_item_says_so(self):
        letter = self.root / "work" / "letter.md"
        self.assertFalse(drafts.named(self.root, "clip", letter))
        self.new(link="work/letter.md")
        self.assertFalse(drafts.named(self.root, "clip", letter), "a file to read is not one to change")
        clipboard.change(self.root, "C1", draft=True)
        self.assertTrue(drafts.named(self.root, opener.from_page(self.root, "clip"), letter))
        about = json.loads(__import__("html").unescape(re.search(r"data-about='([^']*)'", drafts.body(self.root, 0, letter, "clip"))[1]))
        self.assertEqual(about, {"p": "0", "f": "work/letter.md", "from": "clip"})
        self.assertFalse(drafts.named(self.root, "clip", self.root / "ROADMAP.md"))
        clipboard.off(self.root, "C1")
        self.assertFalse(drafts.named(self.root, "clip", letter))

    # ------------------------------------------------ Keep in Chat

    def test_keep_can_be_retried_if_its_note_could_not_be_written(self):
        self.new()
        with patch.object(board, "add_note", side_effect=OSError("No space")), self.assertRaises(OSError):
            clipboard.add_many(self.root, [{"title": "Mint"}], by="person")
        clipboard.add_many(self.root, [{"title": "Mint"}], by="person")
        self.assertEqual([i["title"] for i in clipboard.load(self.root)["items"]], ["Mint", "Water the beds"])
        self.assertEqual(len(self.notes()), 1)

    def test_keep_from_chat_posts_once_and_undo_takes_back_only_that_batch(self):
        base = self.server()
        def post(rows, path="keep", headers=None, project="0"):
            data = urllib.parse.urlencode({"p": project, "from": "turn", "ids" if path == "unkeep" else "rows": json.dumps(rows)})
            request = urllib.request.Request(base + "/clip/" + path, data.encode(), headers or {"Origin": base})
            try:
                with urllib.request.urlopen(request) as response:
                    return response.status, json.loads(response.read() or "null")
            except urllib.error.HTTPError as error:
                return error.code, error.read().decode()

        ideas = [{"title": "One", "line": "First.", "open": True}, {"title": "Two", "open": False}]
        self.assertEqual(post(ideas, headers={"Origin": "https://elsewhere.invalid"})[0], 403)
        self.assertEqual(post(ideas, headers={"X-Colony-Audit": "read-only"})[0], 403)
        for p in ("", "-1", "1", "none"):
            self.assertEqual(post(ideas, project=p)[0], 404)
        for rows in ([], {}, "text", [1], ideas * 21, [{"title": 1}], [{"title": "a", "line": "x" * 301}],
                     [{"title": "a", "open": "false"}], ideas + [{"title": ""}], [{"title": "a" * 201}]):
            self.assertIn(post(rows)[0], (400, 409))
        self.assertEqual(self.notes(), [])
        status, got = post(ideas)
        self.assertEqual((status, got), (200, {"ids": ["C1", "C2"], "href": board.clip_address(self.root), "undo": 600}))
        self.assertEqual((self.item()["line"], self.item().get("later"), self.item("C2")["later"]), ("First.", None, True))
        self.assertEqual(self.last()["anchor"]["chat"], "turn")
        self.assertEqual(board.left_answers(self.root), [], "no second copy in Chat as a pending answer")
        self.new()
        self.assertEqual(post(["C1"], "unkeep")[0], 409)
        self.assertEqual(post(["C3"], "unkeep")[0], 409)
        self.assertEqual(post(got["ids"], "unkeep")[0], 204)
        self.assertEqual([i["id"] for i in clipboard.load(self.root)["items"]], ["C3"])
        self.assertEqual(clipboard.closed(self.root), [])
        self.assertEqual(board.open_notes(self.root), [])
        self.assertEqual(len(self.notes()), 1)
        status, got = post([{"title": "Water", "line": "🌱" * 300}] * 40)
        self.assertEqual((status, len(got["ids"])), (200, 40), "even when a form goes past 64 KiB")

    def test_unkeep_spares_later_work_and_tells_the_agent_quietly_if_it_heard(self):
        clipboard.add_many(self.root, [{"title": name} for name in ("Pots", "Beds", "Soil", "Seeds")], by="person")
        board.delivered(self.root, self.notes())
        clipboard.say(self.root, "C2", "Done.")
        clipboard.change(self.root, "C3", line="Peat-free.")
        self.ask("C4")
        ids = ["C1", "C2", "C3", "C4"]
        clipboard.unkeep(self.root, ids)
        self.assertEqual(clipboard.load(self.root)["items"], [])
        self.assertEqual({i["id"] for i in clipboard.closed(self.root)}, {"C2", "C3", "C4"})
        self.assertEqual(clipboard.named(self.root, "C2")["comments"][0]["text"], "Done.")
        self.assertEqual(clipboard.named(self.root, "C3")["line"], "Peat-free.")
        self.assertFalse(board.due(board.gates(self.root)[0]))
        clipboard.back(self.root, "C2")
        clipboard.unkeep(self.root, ids)
        self.assertEqual(self.item("C2")["title"], "Beds", "a second Undo leaves the restored item alone")
        [notice] = board.open_notes(self.root)
        self.assertTrue(notice["low"] and notice["quiet"] and not notice.get("urgent"))
        self.assertIn("C1, C2, C3, C4", notice["text"])

    def test_unkeep_expires_and_a_delivery_crossing_it_stays_quiet(self):
        with patch.object(board, "now", return_value="2026-12-01T01:00:00Z"):
            clipboard.add_many(self.root, [{"title": "Pots"}], by="person")
        with patch.object(board, "now", return_value="2026-12-01T01:10:01Z"):
            with self.assertRaises(ValueError):
                clipboard.unkeep(self.root, ["C1"])
        self.assertEqual(self.item()["title"], "Pots")
        handed = self.notes()
        with patch.object(board, "now", return_value="2026-12-01T01:09:59Z"):
            clipboard.unkeep(self.root, ["C1"])
        board.delivered(self.root, handed)
        self.assertTrue(self.last()["low"])
        self.assertIn("took back", self.last()["text"])

    @unittest.skipUnless(os.environ.get("COLONY_BROWSER_TEST") == "1", "isolated Chrome/Playwright mounts are needed")
    def test_keep_in_chat_on_phone_and_at_a_desk(self):
        plants = ["Mint", "Oregano", "Thyme", "Basil", "Parsley", "Fennel", "Chives", "Sage", "Lavender", "Dill", "Sorrel", "Rosemary"]
        ideas = "\n".join(f"{n}. **{name}** — {line}" for n, (name, line) in enumerate(zip(plants, [
            "Give it a pot of its own.", "Train it over the edge of a sunny bed.", "Let it fill the gaps between stones.",
            "Sow indoors in spring.", "Give it some shade.", "Leave space for the tall stems.", "Divide clumps in autumn.",
            "Choose a dry spot.", "Line the path.", "Sow several times.", "Pick young leaves.", "Keep it near the kitchen."]), 1))
        replies = [ideas, "Plant after the last frost. Check the forecast first.",
                   "- **Herbs**\n  - Mint\n  - Dill\n- **Fruit** — Try raspberries.",
                   "```python\nprint('Mint')\n```", "| Herb | Pots |\n|---|---|\n| Mint | 2 |",
                   "**In spring** sow seeds.\n\n**In summer** pick leaves.",
                   "\n".join(f"- Bed {n} in the garden" for n in range(21)),
                   "A quiet spot by the gate will give all the young plants more shelter than the path. Then wait."]
        path = Path(self.tmp.name) / "chat.jsonl"
        events = []
        for n, reply in enumerate(replies):
            events.extend([dict(type="user", timestamp=f"2026-10-24T10:{n:02}:00Z",
                                message={"role": "user", "content": "Plan a herb garden." if n == 0 else "What else could we try?"}),
                           dict(type="assistant", timestamp=f"2026-10-24T10:{n:02}:30Z",
                                message={"role": "assistant", "content": [{"type": "text", "text": reply}], "usage": {"input_tokens": 32000}})])
        path.write_text("".join(json.dumps(e) + "\n" for e in events))
        atomic_json(context.file(self.root, "context-session.json"), {"provider": "claude", "id": "garden", "path": str(path)})
        run = subprocess.run(["node", Path(__file__).with_name("keep_browser.js"), self.server(), path],
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(clipboard.load(self.root)["items"], [])

    # ------------------------------------------------ the agent's commands

    def test_the_command_adds_changes_asks_and_closes(self):
        self.assertEqual(self.cli("add", "The letter", "Read it.", "--help-wanted", "your tone", "--file", "work/letter.md", "--open", "Read",
                                  "--draft", "--direction", "Warm")[:2], (0, "C1\n"))
        self.assertEqual(self.cli("add", "Someday", "--idea")[1], "C2\n")
        code, out, _ = self.cli("show")
        self.assertEqual(out, "C1 The letter (they could help: your tone) > work/letter.md\n  Their direction: Warm\nIdeas: 1 (colony clip show --ideas)\n")
        self.assertEqual(self.cli("show", "--ideas")[1], "C2 Someday\n")
        self.assertEqual(self.cli("set", "c1", "--mine", "--no-draft", "--where", "ROADMAP.md", "--direction", "")[0], 0)
        self.assertEqual({k: self.item().get(k) for k in ("help", "draft", "where", "direction", "link")},
                         {"help": None, "draft": None, "where": "ROADMAP.md", "direction": None, "link": "work/letter.md"})
        self.assertEqual(self.cli("set", "C2", "--now")[0], 0)
        self.assertNotIn("later", self.item("C2"))
        clipboard.act(self.root, "C1", "hide")
        with patch("colony.continuation.tick"):
            code, out, err = self.cli("ask", "C1", "Send it?", "--option", "Yes", "--option", "No", "--recommended", "Yes")
            self.assertEqual((code, err), (0, ""))
            self.assertIn("opens C1 on the Clipboard", out)
            self.assertEqual(self.cli("ask", "C1", "Again?")[0], 2)
        [gate] = board.gates(self.root)
        self.assertEqual((gate["open"], gate["why"], gate["recommended"]), ("clip:C1", "Read it.", "Yes"))
        self.assertEqual((self.item()["asked"], self.item().get("hidden")), (gate["id"], None))
        self.assertEqual(self.cli("unask", "C1", "Moot.")[0], 0)
        self.assertNotIn("asked", self.item())
        self.assertEqual(self.cli("say", "C1", "Sent.")[0], 0)
        self.assertEqual(self.cli("off", "C1", "--outcome", "Sent Friday.")[0], 0)
        self.assertRegex(self.cli("read", "C1")[1], r"(?s)C1 The letter.*in the Archive.*Sent Friday\..*- agent, .*: Sent\.")
        self.assertEqual(self.cli("back", "C1")[0], 0)
        self.assertEqual(self.cli("note", "Two wait.")[0], 0)
        self.assertIn("Two wait.", self.cli("show")[1])
        self.assertEqual(self.cli("set", "C1", "--file", "none.md")[0], 2)
        self.assertEqual([n for n in self.notes() if n["author"] == "person"], [])

    def test_a_long_library_gives_its_headings_first_and_what_is_kept_at_the_top(self):
        def run(*args):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(["pins", *args])
            return code, out.getvalue() + err.getvalue()
        made = [pins.add(self.root, "ROADMAP.md", f"Entry {n}", group="Beds" if n % 2 else "Tools") for n in range(12)]
        self.assertIn("Entry 3", run()[1], "short enough to list whole")
        pins.add(self.root, "ROADMAP.md", "Loose")
        self.assertEqual(run("--top", made[3]["id"])[0], 0)
        self.assertTrue(pins.get(self.root, made[3]["id"])["top"])
        code, out = run()
        self.assertIn('"Beds" (6)', out)
        self.assertIn("Entry 3", out)
        self.assertNotIn("Entry 1 ", out)
        out = run("beds")[1]
        self.assertIn("Entry 3", out.splitlines()[1], "the top one first")
        self.assertNotIn("Entry 2", out)
        self.assertIn("Loose", run("--all")[1])
        self.assertEqual(run("Nowhere")[0], 2)
        pins.archive(self.root, made[3]["id"]); pins.restore(self.root, made[3]["id"])
        self.assertTrue(pins.get(self.root, made[3]["id"])["top"])
        run("--untop", made[3]["id"])
        self.assertNotIn("top", pins.get(self.root, made[3]["id"]))
        self.assertEqual(pins.headings(self.root), [("Tools", 6), ("Beds", 6)] if pins.headings(self.root)[0][0] == "Tools" else [("Beds", 6), ("Tools", 6)])


if __name__ == "__main__":
    unittest.main()
