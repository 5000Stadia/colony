import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from colony import board, corrections as c, lessons, rules, warning_signs as ws


class CorrectionsTest(unittest.TestCase):
    NOW = ws.stamp("2026-04-28T12:00:00Z")

    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(folder) / "orchard"
        self.root.mkdir()
        self.enterContext(patch.dict(os.environ, {"COLONY_BOARD_HOME": str(Path(folder) / "home")}))
        self.enterContext(patch.object(board, "now", lambda: ws.iso(self.NOW)))

    def kind(self, name, count, cause="judgment"):
        return {"kind": name, "cause": cause, "text": f"{name} is easy to miss when entering harvest data.",
                "cases": [{"id": f"{name}{i}", "at": ws.iso(self.NOW - i * c.DAY - 60),
                           "seat": self.root.name, "ref": f"n{i}"} for i in range(count)]}

    def reading(self, *kinds, checked=(), reviews=()):
        return {"kinds": kinds, "checked": [s.casefold() for s in checked], "reviews": reviews}

    def adopt(self, *kinds, checked=(), complete=True):
        c.adopt_patterns(self.root, self.reading(*kinds, checked=checked), self.NOW, self.NOW - c.WEEK, complete)
        return {r["kind"]: r for r in lessons.correction_rows(self.root) if r["state"] == "adopted"}

    def test_cap_and_only_stronger_replaces(self):
        ordinary = lessons.adopt("show", "Check the link.", "One broken link.", self.root)
        active = self.adopt(self.kind("Apple", 4), self.kind("Pear", 3), self.kind("Plum", 2), self.kind("Grape", 2))
        self.assertEqual(len(active), 3)
        weaker = set(active) - {"Apple", "Pear"}
        self.assertEqual(set(self.adopt(self.kind("Cherry", 2))), set(active))
        self.assertEqual(set(self.adopt(self.kind("Cherry", 3))), {"Apple", "Pear", "Cherry"})
        retired = [r for r in lessons.correction_rows(self.root) if r["state"] == "retired"]
        self.assertEqual([(r["kind"], r["reason"]) for r in retired], [(weaker.pop(), "replaced")])
        self.assertEqual(lessons.standing("show", self.root)[0]["id"], ordinary["id"])

    def test_retirement_by_complete_window_and_return(self):
        self.adopt(self.kind("Quiet", 2), self.kind("Same", 2), self.kind("Down", 3))
        self.NOW += c.WINDOW
        later = [self.kind("Same", 2), self.kind("Down", 1)]
        checked = ["Quiet", "Same", "Down"]
        self.assertEqual(len(self.adopt(*later, checked=checked, complete=False)), 3)
        self.assertEqual(set(self.adopt(*later, checked=checked)), {"Down"})
        found = {r["kind"]: r.get("reason") for r in lessons.correction_rows(self.root)}
        self.assertEqual(found, {"Quiet": "stopped", "Same": "ineffective", "Down": None})
        self.NOW += 3 * c.DAY
        self.assertEqual(set(self.adopt(self.kind("Quiet", 2), self.kind("Same", 2))), {"Quiet", "Down"})

    def test_reports_to_project_or_colony(self):
        read = self.reading(self.kind("Misleading harness", 2, "colony"), self.kind("Brittle test", 2, "test"),
                            self.kind("Broken picker", 2, "tool"))
        colony = self.root.parent / "colony"
        with (patch.object(board, "colony_project", return_value=colony),
              patch.object(board, "registry", return_value={"settings": {"messaging": True}, "projects": [str(self.root)], "roots": []}),
              patch("colony.mail.send_name", return_value="colony"), patch("colony.mail.resolve", return_value=colony),
              patch("colony.mail.reader", return_value=colony), patch("colony.mail.send") as send):
            reported = {}
            for _ in range(2):
                c.apply(self.root, self.root, [self.root], read, self.NOW, self.NOW - c.WEEK, True, reported)
        send.assert_called_once()
        self.assertTrue(send.call_args.kwargs["dev"])
        self.assertEqual(send.call_args.kwargs["by"], "colony", "colony's read, not the project's agent")
        self.assertEqual(len(board.notes(self.root)), 2)
        self.assertTrue(all(n["quiet"] for n in board.notes(self.root)))
        # a fault to check and fix, carried as colony's read: not a retired steward's rule to put to the person
        shown = board.render_notes(board.notes(self.root), "Notes:")
        self.assertIn("fix it if it does", shown)
        self.assertNotIn("steward", shown)
        self.assertNotIn("colony gate", shown)
        self.assertEqual(lessons.correction_rows(self.root), [])

    def test_rule_review_is_a_regular_card_and_leaves_rule_alone(self):
        rule = rules.add(self.root, "Inspect every crate.", "Look at every crate before shipping.")
        original = (self.root / ".board" / rules.FILE).read_bytes()
        self.NOW += 2 * c.DAY
        cases = self.kind("Inspected twice", 1)["cases"]
        read = self.reading(reviews=[{"rule": rule["id"], "cases": cases, "why": "A crate was inspected twice.",
                                      "narrow": "Inspect once when a crate is sealed.", "tradeoff": "Fewer checks."}])
        for _ in range(2):
            c.apply(self.root, self.root, [self.root], read, self.NOW, self.NOW - c.WEEK, True, {})
        cards = board.waiting_items(self.root, snap={"state": "off"})
        self.assertEqual(len(cards), 1)
        gate = cards[0]["gate"]
        self.assertEqual(gate["rule_review"], rule["id"])
        self.assertEqual(gate["recommended"], "Narrow the rule")
        self.assertEqual(set(gate["options"]), set(gate["sides"]))
        self.assertNotIn("Choose for me", board.gate_choices("orchard", gate, "/inbox"))
        board.answer_gate(self.root, gate["id"], "Narrow the rule")
        self.assertEqual((self.root / ".board" / rules.FILE).read_bytes(), original)
        self.assertEqual(c.evidence([self.root], self.NOW - c.WEEK, self.NOW + 1), [])

    def test_session_and_mid_session_and_persons_retire(self):
        row = self.adopt(self.kind("Skipped label", 2))["Skipped label"]
        self.assertIn("use your judgment", lessons.session_text(self.root))
        self.assertEqual(lessons.session_text(self.root), "")
        self.assertIn(row["text"], lessons.session_text(self.root, session=True))
        self.assertIn("Correction pattern", board.lessons_kept())
        lessons.decide(row["id"], "retire")
        self.NOW += c.WEEK
        self.assertEqual(self.adopt(self.kind("Skipped label", 3)), {})
        self.assertEqual(lessons.session_text(self.root, session=True), "")

    def test_reads_messages_notes_and_gate_answers_once(self):
        at = ws.iso(self.NOW)
        board.append(self.root, "messages.jsonl", {"type": "message", "at": at, "text": "Open the side door."})
        board.add_note(self.root, None, "The drawer sticks.", author="person")
        board.add_note(self.root, None, "I meant the other door.", author="agent")
        gate = board.add_gate(self.root, "Is the fruit ready?")
        board.answer_gate(self.root, gate["id"], "It froze in the box.")
        rows = c.evidence([self.root], self.NOW, self.NOW + 1)
        self.assertEqual({r["text"] for r in rows}, {"Open the side door.", "The drawer sticks.", "It froze in the box."})
        self.assertEqual(len(rows), 3)
        self.assertEqual(next(r for r in rows if r["source"] == "answer")["question"], gate["question"])

    def test_repeats_need_distinct_evidence_within_28_days(self):
        a, b = self.kind("One kind", 2)["cases"]
        self.assertFalse(c.repeats([a, a]))
        self.assertFalse(c.repeats([a, dict(b, at=ws.iso(self.NOW - 29*c.DAY))]))
        self.assertTrue(c.repeats([a, b]))
        reading = c.parse(json.dumps({"kinds": [{"kind": "Bogus", "cause": "tool", "cases": ["unknown"], "text": "Fix it."}],
                                      "checked": [], "rules": []}), [a, b], [])
        self.assertEqual((reading["kinds"], reading["dropped"]), ([], 1))

    def test_one_slip_in_a_reading_drops_its_row_not_the_reading(self):
        a, b = self.kind("One kind", 2)["cases"]
        text = json.dumps({"kinds": [{"kind": "Doors", "cause": "judgment", "cases": [a["id"], b["id"], "made-up"],
                                      "text": "Doors open the other way here."},
                                     {"kind": "Long", "cause": "judgment", "cases": [a["id"]], "text": "x" * 2000},
                                     {"kind": "Gone", "cause": "tool", "cases": ["made-up"], "text": "Fix it."}],
                           "checked": [], "rules": [{"rule": "u-none", "cases": [a["id"]], "why": "w", "narrow": "n",
                                                     "tradeoff": "t"}]})
        reading = c.parse(text, [a, b], [])
        self.assertEqual([(k["kind"], len(k["cases"])) for k in reading["kinds"]], [("Doors", 2)])
        self.assertEqual((reading["reviews"], reading["dropped"]), ([], 4))
        with patch.object(c.architect, "strongest", return_value={"program": "claude", "model": "m", "effort": "low"}):
            got, measure, complete = c.model_read(self.root, [a, b], [], [], ask=lambda *x, **k: {"text": text})
        self.assertEqual((len(got["kinds"]), measure["dropped"], complete), (1, 4, False))

    def test_no_model_for_empty_week_and_one_chores_pick_for_due_week(self):
        with patch.object(c.architect, "strongest") as strongest, patch.object(c, "born", return_value=self.NOW):
            c.tick(self.root, self.root, [self.root], self.NOW)
            strongest.assert_not_called()
            board.add_note(self.root, None, "The labels are backwards.", author="person")
            c.tick(self.root, self.root, [self.root], self.NOW + c.DAY)
            strongest.assert_not_called()
            strongest.return_value = {"program": "claude", "model": "example", "effort": "low"}
            answer = {"text": '{"kinds":[],"rules":[],"checked":[]}', "cost": 0.01}
            with patch("colony.consult.ask", return_value=answer) as ask:
                c.tick(self.root, self.root, [self.root], self.NOW + c.WEEK)
                c.tick(self.root, self.root, [self.root], self.NOW + c.WEEK + 10)
            strongest.assert_called_once_with(self.root, tier="chores", available_at=self.NOW + c.WEEK)
            ask.assert_called_once()

    def test_a_projects_week_turns_at_its_own_creation_time_however_its_reading_last_ran(self):
        # Dec 23: six projects' weekly readings ran within four minutes, as the reading had come to them all on one day
        monday, last = self.NOW - 40 * c.DAY, self.NOW
        starts = [monday + n * c.DAY for n in range(7)]
        def first(start):
            return next(t for t in range(int(last), int(last + 2 * c.WEEK), 3600) if c.due(last, start, t))
        turns = [first(s) for s in starts]
        self.assertEqual(len({(t // c.DAY) % 7 for t in turns}), 7, "seven projects made on seven days: seven weekdays")
        for s, t in zip(starts, turns):
            self.assertLess((t - s) % c.WEEK, 3600, "at its own hour")
            self.assertGreaterEqual(t - last, c.WEEK / 2)
            self.assertFalse(c.due(t, s, t + c.WEEK - 3600))
            self.assertTrue(c.due(t, s, t + c.WEEK))
        self.assertAlmostEqual(c.born(self.root), time.time(), delta=60)

    def test_a_quiet_week_asks_no_model_though_older_corrections_are_in_view(self):
        # Dec 24: a project silent since Dec 5 had its old corrections read, and paid for, again on Dec 23
        board.add_note(self.root, None, "The labels are backwards.", author="person")
        said = ws.stamp(board.now()) + 1
        with patch.object(c, "born", return_value=said), patch.object(c, "apply"), \
                patch.object(c, "model_read", return_value=({"kinds": []}, {"cost": 0.01}, True)) as read:
            c.tick(self.root, self.root, [self.root], said)
            c.tick(self.root, self.root, [self.root], said + c.WEEK)
            self.assertEqual(read.call_count, 1, "nothing said since: not read again")
            with patch.object(board, "now", return_value=ws.iso(said + 10 * c.DAY)):
                board.add_note(self.root, None, "The new ones are too small.", author="person")
            c.tick(self.root, self.root, [self.root], said + 2 * c.WEEK)
            self.assertEqual(read.call_count, 2, "a week with something said is read, on the same turn as ever")

    def test_retries_a_partial_write_without_buying_another_read(self):
        reading = self.reading(self.kind("Skipped label", 2))
        with patch.object(c, "model_read", return_value=(reading, {"cost": 0.01}, True)) as read:
            with patch.object(c, "apply", side_effect=OSError), self.assertRaises(OSError):
                c.tick(self.root, self.root, [self.root], self.NOW)
            c.tick(self.root, self.root, [self.root], self.NOW + 10)
        read.assert_called_once()
        self.assertEqual(len(lessons.correction_rows(self.root)), 1)
        self.assertEqual(len(board.read(self.root, "corrections.jsonl")), 1)
