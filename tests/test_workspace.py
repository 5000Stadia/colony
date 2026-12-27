"""The Workspace on the board (R379): one tab for the Clipboard, the Library, what was shown and the Archive, each act on
it, New to see in the Inbox, and a file opened beside the list."""
import json
import os
import subprocess
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from colony import board, clipboard, drafts, inbox, opener, pins, showcase, workspace_page
from tests.test_board import BoardBase

HERE = Path(__file__).parent


class WorkspaceTest(BoardBase):
    def setUp(self):
        super().setUp()
        board.track(self.root)
        (self.root / "plan.md").write_text("# The plan\n\nBeans first.\n")

    def server(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.base = f"http://127.0.0.1:{httpd.server_address[1]}"
        return self.base

    def get(self, path, **headers):
        with urllib.request.urlopen(urllib.request.Request(self.base + path, headers=headers)) as r:
            return r.read().decode()

    def post(self, path, headers=None, **form):
        try:
            with urllib.request.urlopen(urllib.request.Request(self.base + path, headers=headers or {}, data=urllib.parse.urlencode(form).encode())) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as err:
            return err.code, err.read().decode()

    def page(self, view, **kw):
        return board.render(board.registry(), 0, view, **kw)

    def item(self, title="Second water meter", line="One serves both halves.", **kw):
        return clipboard.add(self.root, title, line, by="agent", **kw)

    def test_one_tab_holds_them_all_and_lands_where_there_is_something(self):
        tab = lambda: board.tabs(0, "chat", self.root).split("data-view='workspace'")[1].split("</a>")[0]
        names = [x.split("'")[0] for x in board.tabs(0, "chat", self.root).split("<a ")[0:] for x in x.split("data-view='")[1:2]]
        self.assertEqual(names[1:], ["overview", "chat", "workspace", "roadmap", "console"])
        self.assertIn("&view=library'", tab(), "nothing on the clipboard: the Library side")
        self.item("Bees", later=True)
        self.assertIn("&view=workspace'", tab(), "an idea alone counts")
        for view in workspace_page.VIEWS:
            page = self.page(view)
            self.assertIn(f"class='tabs' data-view='{view}'", page)
            self.assertIn("class='on' data-view='workspace'", page, f"{view} lights the same tab")
            self.assertIn("class='wsswitch'", page)

    def test_the_tab_is_marked_for_what_is_new_in_either_and_each_view_clears_its_own(self):
        pins.add(self.root, "plan.md", announce=True)
        showcase.add(self.root, "The map", "tap a bed")
        marked = lambda view: "New in Workspace" in board.tabs(0, view, self.root)
        self.assertTrue(marked("workspace"))
        self.assertTrue(marked("library"), "the showing is still unseen")
        self.assertFalse(marked("showcase"))
        self.assertFalse(marked("chat"))

    def test_rows_stand_under_what_they_ask_of_the_person(self):
        self.item("Photos", help="Any from two summers ago")
        self.item("Signs")
        self.item("Bees", later=True)
        old = self.item("An old thing")
        clipboard.act(self.root, old["id"], "hide")
        asked = self.item("Which beds?", direction="Keep the reachable one")
        board.add_gate(self.root, "Do both go to the school?", why="They plant on the 9th", options=["Both", "One"], recommended="One", link="clip:" + asked["id"])
        side = workspace_page.side_html(0, self.root)
        at = [side.index(x) for x in (">Needs you</h2>", ">You could help</h2>", ">In progress</h2>", ">Ideas<", ">Hidden<", "keeps in mind<")]
        self.assertEqual(at, sorted(at))
        self.assertIn("<small>Any from two summers ago</small>", side, "the input that would help is the row's second line")
        row = side.split(f"id='{asked['id']}'")[1].split("</details>")[0]
        for words in ("Do both go to the school?", "They plant on the 9th", "value='One' class='choice rec'><span class='tag'>Recommended</span>One", "Your direction", "Keep the reachable one"):
            self.assertIn(words, row)
        self.assertNotIn("data-act='hide'", row, "what needs them can't be put out of sight")
        self.assertIn(board.e(clipboard.carry(self.root)), side, "what the agent carries, word for word")
        # what its agent weighed is on the tap, as in the Inbox; an outside step is released from its card alone
        gate = {"question": "Which?", "options": ["Both", "One"], "recommended": "One", "sides": {"One": {"for": "Reachable"}}, "because": "It is by the gate"}
        said = workspace_page.question(0, self.root, asked, gate)
        self.assertIn("<b>One</b><span class='rpro'>+ Reachable</span><span class='rwhy'>Why this one: It is by the gate</span>", said)
        held = workspace_page.question(0, self.root, asked, dict(gate, hold={"id": "h1"}))
        self.assertIn("Answer it in the Inbox", held)
        self.assertNotIn("<form", held)

    def test_each_act_is_in_the_store_and_the_side_comes_back(self):
        self.server()
        a = self.item()
        act = lambda what, **kw: self.post("/clip", p=0, id=a["id"], what=what, **kw)
        for what, form, check in (("comment", {"text": "Is it the only way?"}, lambda i: i["comments"][-1]["text"] == "Is it the only way?"),
                                  ("direction", {"text": "One page"}, lambda i: i["direction"] == "One page"),
                                  ("edit", {"title": "A second meter", "line": "Six weeks"}, lambda i: (i["title"], i["line"]) == ("A second meter", "Six weeks")),
                                  ("hide", {}, lambda i: i["hidden"]), ("show", {}, lambda i: not i.get("hidden")),
                                  ("later", {}, lambda i: i["later"]), ("open", {}, lambda i: not i.get("later")),
                                  ("direction", {"text": ""}, lambda i: not i.get("direction"))):
            status, side = act(what, **form)
            self.assertEqual(status, 200, side)
            self.assertIn(f"id='{a['id']}'", side)
            self.assertNotIn("<html", side, "the side alone")
            self.assertTrue(check(clipboard.item(self.root, a["id"])), what)
        self.assertEqual(act("archive", text="Done another way", now=1)[0], 200)
        self.assertIsNone(clipboard.item(self.root, a["id"]))
        status, why = act("comment", text="late")
        self.assertEqual(status, 409)
        self.assertNotIn("<", why, "a plain sentence, and nothing lost")
        self.assertEqual(self.post("/clip", p=0, id=a["id"], what="nonsense")[0], 400)
        self.post("/clip", p=0, what="add", title="Rain barrels", text="Off the shed", later=1)
        self.assertTrue(clipboard.load(self.root)["items"][0]["later"])
        self.assertEqual(self.post("/clip", {"Origin": "https://elsewhere.example"}, p=0, what="add", title="Not theirs")[0], 403)

    def test_an_answer_there_answers_the_question(self):
        self.server()
        a = self.item()
        g = board.add_gate(self.root, "Which?", options=["Both", "One"], link="clip:" + a["id"])
        self.assertIn("Which?", self.get("/clip?n=plants"))
        self.assertEqual(self.post("/clip", p=0, id=a["id"], what="answer", text="One\nthe near one", now=1)[0], 200)
        self.assertIn("One", next(x for x in board.gates(self.root) if x["id"] == g["id"])["answer"])
        self.assertNotIn(">Needs you</h2>", self.get("/clip?n=plants"))

    def test_a_damaged_clipboard_says_so_and_the_rest_still_opens(self):
        self.item()
        (self.root / ".board" / "clipboard.json").write_text("{not json")
        self.assertIn("can&#x27;t be read, and nothing was changed", self.page("workspace"))
        for view in ("library", "archive", "chat"):
            self.assertIn("data-view='workspace'", self.page(view))
        self.server()
        self.assertEqual(self.post("/clip", p=0, what="add", title="x")[0], 409)

    def test_the_library_keeps_at_the_top_says_what_is_in_use_and_finds_the_rest(self):
        self.server()
        pin = pins.add(self.root, "plan.md", "The plan", "what we go by", group="Growing")
        a = self.item("Plant the beans", link="plan.md")
        gone = pins.add(self.root, "https://example.org/old", "Old prices")
        pins.archive(self.root, gone["id"], "stale")
        shown = showcase.add(self.root, "The bed map", "tap one", link="plan.md")
        self.post("/pin/top", p=0, id=pin["id"], on=1)
        self.assertTrue(pins.get(self.root, pin["id"])["top"])
        page = self.page("library")
        top = page.split("class='libtop'")[1].split("</details>")[0]
        self.assertIn("The plan", top)
        self.assertEqual(page.count("<span class='pt'>📄 The plan</span>"), 1, "not listed twice")
        self.assertIn(f"href='{board.e(board.clip_address(self.root, a['id']))}'", page)
        self.assertIn("In use: Plant the beans", page)
        self.assertIn("data-find='the plan what we go by growing'", page)
        self.assertIn(f"view=showcase#s-{shown['id']}", page)
        self.assertIn(f"view=archive#a-{gone['id']}", page)
        self.post("/pin/top", p=0, id=pin["id"], on=0)
        self.assertNotIn("class='libtop'", self.page("library"))

    def test_a_showing_can_be_kept_in_the_library_once(self):
        self.server()
        showcase.add(self.root, "The bed map", "tap one", link="plan.md")
        self.assertIn("Keep in the Library", self.page("showcase"))
        self.post("/pin", p=0, target="plan.md", title="The bed map", back="/?n=plants&view=showcase")
        self.assertEqual([p["title"] for p in pins.pins(self.root)], ["The bed map"])
        self.assertNotIn("Keep in the Library", self.page("showcase"))

    def test_one_archive_for_both_and_each_comes_back(self):
        self.server()
        a = self.item("The fence")
        clipboard.say(self.root, a["id"], "Lower is cheaper")
        clipboard.off(self.root, a["id"], "Built, 4 feet")
        pin = pins.add(self.root, "plan.md", "The plan")
        pins.archive(self.root, pin["id"], "replaced", by="person")
        page = self.page("archive")
        for words in ("The fence", "Built, 4 feet", "by plants", "Lower is cheaper", "The plan", "replaced", "by you"):
            self.assertIn(words, page)
        self.assertIn("Archive <span class='wsn'>2</span>", self.page("workspace"))
        self.assertIn("Archive <span class='wsn'>2</span>", self.page("library"))
        status, page = self.post("/clip", p=0, id=a["id"], what="back", back="/?n=plants&view=archive")
        self.assertIn("<html", page, "restored from its page, it comes back to it")
        self.post("/pin/restore", p=0, id=pin["id"])
        self.assertTrue(clipboard.item(self.root, a["id"]) and pins.pins(self.root))
        self.assertIn("Nothing archived yet", self.page("archive"))

    def test_the_inbox_shows_what_is_new_to_see_uncounted(self):
        self.server()
        self.assertNotIn("New to see", inbox.html(board.registry()))
        old = {"type": "entry", "id": "sold", "at": "2020-01-01T00:00:00Z", "title": "Long ago", "what": "x", "try": "", "link": ""}
        board.append(self.root, showcase.FILE, old)
        self.assertNotIn("New to see", inbox.html(board.registry()), "two weeks, then it is no news")
        for n in range(3):
            last = showcase.add(self.root, f"Map {n}", "tap", link="plan.md" if n == 2 else "")
        got = inbox.html(board.registry())
        self.assertIn("Map 2", got)
        self.assertNotIn("Map 1<", got, "a row a project")
        self.assertIn("+2 more", got)
        self.assertIn(f"&amp;s={last['id']}", got)
        self.assertNotIn("class='bubble'>3", got)
        self.assertNotIn("New to see", inbox.html(board.registry(), part="try"))
        self.get(f"/open?n=plants&f=plan.md&s={last['id']}")
        self.assertIn("Map 1<", inbox.html(board.registry()), "opened, it is seen")
        self.post("/inbox/seen", back="/inbox")
        self.assertNotIn("New to see", inbox.html(board.registry()))

    def test_a_file_beside_the_list_is_the_openers_page_without_the_board(self):
        self.server()
        showcase.add(self.root, "The plan", "read it", link="plan.md")
        self.item("The plan", link="plan.md", draft=True)
        side = self.get("/open?n=plants&f=plan.md&from=clip&side=1", **{"Sec-Fetch-Dest": "iframe"})
        self.assertIn("<body class='beside'", side)
        self.assertIn("class='draft'", side, "a draft is changed there as on its own page")
        for board_part in ("<nav", "player.js", "composer"):
            self.assertNotIn(board_part, side)
        self.assertFalse(workspace_page.unread(self.root), "read there, it is seen")
        whole = self.get("/open?n=plants&f=plan.md&from=clip")
        self.assertIn("<nav", whole)
        self.assertIn("Back to Clipboard", whole)

    def test_the_way_back_from_an_items_file_is_the_item(self):
        a = self.item("The plan", link="plan.md")
        self.assertEqual(opener.came_from("", 0, self.root, page="clip", rel="plan.md")[0], board.clip_address(self.root, a["id"]))

    @unittest.skipUnless(os.environ.get("COLONY_BROWSER_TEST") == "1", "isolated Chrome/Playwright mounts are needed")
    def test_every_act_in_a_browser(self):
        self.server()
        a = self.item("Second water meter", link="plan.md", open="Read the plan", draft=True)
        self.item("Photos", help="Any from two summers ago")
        self.item("Bees", later=True)
        q = self.item("Which beds?")
        board.add_gate(self.root, "Both to the school?", options=["Both", "One"], recommended="One", link="clip:" + q["id"])
        pins.add(self.root, "plan.md", "The plan")
        pins.add(self.root, "https://example.org/prices", "Prices")
        showcase.add(self.root, "The bed map", "tap one", link="plan.md")
        got = subprocess.run(["node", str(HERE / "workspace_browser.js"), self.base, str(self.root)], capture_output=True, text=True, timeout=150)
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        self.assertEqual(clipboard.load(self.root)["items"][0]["title"], "Rain barrels")
        self.assertEqual(clipboard.item(self.root, a["id"])["direction"], "Keep it to one page")
        self.assertEqual([g["answer"].split("\n")[0] for g in board.gates(self.root)], ["One"])


if __name__ == "__main__":
    unittest.main()
