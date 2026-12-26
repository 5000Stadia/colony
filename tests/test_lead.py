"""Shared-plan ownership, Git engagement and candidate review in isolated projects."""
import time
import json
import re
import io
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import MagicMock, patch

from colony import board, cli, console, continuation, lead, progress, providers, vision

PLAN = '''# Roadmap

## Vision
A usable garden.

## M1 — Useful version
- [x] R1 Foundation
- [ ] R2 Water log (after R1)
- [ ] R3 Reminders (after R1)

## M2 — Complete version
- [ ] R4 Sharing

## M9 — Later
- [ ] R9 Experiments
'''


class LeadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.env = patch.dict(os.environ, {'COLONY_BOARD_HOME': str(self.base / 'home')})
        self.env.start(); self.addCleanup(self.env.stop)
        for key in ('COLONY_PROJECT', 'COLONY_CONSOLE'):
            if key in os.environ:
                old = os.environ.pop(key)
                self.addCleanup(os.environ.__setitem__, key, old)
        self.root = self.base / 'garden'; self.root.mkdir()
        self.helper = self.base / 'garden-codex'; self.helper.mkdir()
        self.other = self.base / 'garden-other'; self.other.mkdir()
        for root in (self.root, self.helper, self.other):
            (root / '.board').mkdir()
        board.save_registry(dict(roots=[], projects=[str(self.root), str(self.helper), str(self.other)], settings={'messaging': False}))
        lead.git(self.root, 'init', '-q', '-b', 'main')
        lead.git(self.root, 'config', 'user.name', 'Fixture')
        lead.git(self.root, 'config', 'user.email', 'fixture@users.noreply.github.com')
        (self.root / 'ROADMAP.md').write_text(PLAN)
        (self.root / 'file.txt').write_text('original\n')
        (self.root / '.gitignore').write_text('.board/\n.codex/\n.claude/\n')
        self.commit(self.root, 'Foundation')
        vision.observe(self.root)
        self.initial = lead.git(self.root, 'rev-parse', 'HEAD')

    def commit(self, root, text, *, hooks=False):
        # Fixture commits stand for any agent's work, so colony's commit stamp stays out unless a test wants it.
        lead.git(root, 'add', '--all')
        lead.git(root, *(() if hooks else ('-c', 'core.hooksPath=/dev/null')), 'commit', '-qm', text)
        return lead.git(root, 'rev-parse', 'HEAD')

    def test_the_records_are_read_again_as_they_change_and_a_readers_changes_stay_its_own(self):
        # Nov 29: a page asked for its groups 437 times, each a parse of the whole file; now parsed as its bytes change
        me = str(self.root.resolve())
        with lead.locked() as data:
            data['g1'] = dict(id='g1', canonical=me, members=[me], lead=me, generation=0, owners={}, assignments={},
                              checkpoints=[], goals={}, paused=False)
        lead.group(self.root)['owners']['R2'] = 'someone'
        self.assertEqual(lead.group(self.root)['owners'], {}, "a reader's change never reaches the next reader")
        with lead.locked() as data:
            data['g1']['owners']['R3'] = str(self.helper)
        self.assertEqual(lead.group(self.root)['owners'], {'R3': str(self.helper)}, 'a change to the file is read')

    def test_a_handoff_waits_on_the_agents_work_not_on_wiring_colony_rewrote(self):
        tracked = ['CLAUDE.md', 'AGENTS.md', '.claude/settings.json', '.claude/agents/colony-routine.md',
                   '.board/asks.jsonl']
        for name in tracked:
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text('as committed\n')
        lead.git(self.root, 'add', '--force', *tracked)
        self.commit(self.root, 'A project that tracks its wiring and its .board')
        for name in tracked:
            (self.root / name).write_text('rewritten by colony\n')
        self.assertFalse(lead.clean(self.root))
        self.assertTrue(lead.clean(self.root, wiring_aside=True))
        lead.pair(self.root, self.helper, actor=self.root)
        lead.tested(self.root, 'HEAD', 'fixture passed', actor=self.root)    # nor does recording what was tested
        (self.root / 'file.txt').write_text('work in flight\n')
        self.assertFalse(lead.clean(self.root, wiring_aside=True))
        with self.assertRaises(ValueError):
            lead.tested(self.root, 'HEAD', 'fixture passed', actor=self.root)
        (self.root / 'file.txt').write_text('original\n')
        lead.tested(self.root, 'HEAD', 'fixture passed', actor=self.root)
        # the lead's own item hands back past the wiring too (Nov 24: a moved lead's finished item could not)
        lead.start_item(self.root, 'R2', actor=self.root)
        self.assertEqual(lead.handback(self.root, 'R2', actor=self.root)['state'], 'handback')

    def test_a_project_whose_lead_moved_is_written_to_and_nested_through_its_new_lead(self):
        # Nov 24: after a switch to a Codex lead, mail to the project waited unseen with the outgoing lead, and the
        # new lead read that its project was in no nest
        from colony import mail, nest
        board.set_setting('messaging', True)
        nest.join(self.root, 'Plots')
        nest.join(self.other, 'Plots')
        lead.pair(self.root, self.helper, actor=self.root)
        self.assertEqual(mail.send('garden', 'Before the switch.')['to'], 'garden', 'mail follows only a moved lead')
        lead.switch(self.root, self.helper)
        lead.finish_handoff(self.root, lead.info(self.root)['generation'])
        sent = mail.send('garden', 'The water log is ready to join.')
        self.assertEqual(sent['to'], 'garden-codex')
        self.assertEqual([m['text'] for m in mail.inbox(self.helper)], ['The water log is ready to join.'])
        self.assertEqual(mail.send('garden-other', 'To a member by its own name.')['to'], 'garden-other')
        self.assertEqual(nest.nest_of(self.helper), 'Plots')
        self.assertEqual(nest.nestmates(self.helper), [self.other.resolve()])

    def test_while_the_lead_moves_mail_reaches_the_incoming_lead_and_the_outgoing_one_commits_its_plan(self):
        # Nov 24, a lead moving back: the outgoing lead's plan change could not be committed, yet the handoff waited
        # on a clean tree; and its handover, mailed to the project, came back to itself
        from colony import mail
        board.set_setting('messaging', True)
        lead.pair(self.root, self.helper, actor=self.root)
        lead.switch(self.root, self.helper)
        self.assertTrue(any('it has not moved yet' in n['text'] and 'change no plan or assignment until' in n['text']
                            for n in board.notes(self.helper)), 'the incoming lead is told the switch is pending')
        self.assertEqual(mail.send('garden', 'To the project while its lead moves.')['to'], 'garden-codex')
        lead.finish_handoff(self.root, lead.info(self.root)['generation'])
        with patch.object(board, 'root_of', return_value=self.helper):     # the lead writes to its own project
            self.assertEqual(mail.send('garden', 'Never back to its sender.')['to'], 'garden')
        lead.switch(self.helper, self.root)
        self.assertEqual(mail.send('garden', 'The handover.')['to'], 'garden', 'the incoming lead reads it')
        path = self.root / 'ROADMAP.md'
        path.write_text(path.read_text().replace('[ ] R2', '[~] R2'))
        self.assertTrue(lead.commit_plan(self.root, 'Plan in flight', actor=self.helper))
        self.assertTrue(lead.clean(self.root, wiring_aside=True))
        with self.assertRaisesRegex(ValueError, 'still landing'):
            lead.assign(self.root, 'R3', self.helper, actor=self.helper)

    def pair(self):
        lead.pair(self.root, self.helper, actor=self.root)
        lead.tested(self.root, self.initial, 'fixture passed', actor=self.root)

    def helper_job(self, item='R2', member=None):
        member = member or self.helper
        lead.assign(self.root, item, member, actor=self.root)
        return lead.start_item(self.root, item, actor=member)

    def completed_candidate(self):
        self.pair()
        checkpoint = progress.define(self.root, 'M1', 'Water log works', 'R2 works', items=['R2'])
        progress.start(self.root, checkpoint['id'], source=self.root)
        path = self.root / 'ROADMAP.md'
        path.write_text(path.read_text().replace('[ ] R2', '[?] R2'))
        commit = self.commit(self.root, 'Built water log')
        lead.tested(self.root, commit, 'fixture passed')
        artifact = self.base / 'deliverable.txt'
        artifact.write_text('A completed water log')
        return progress.ready(self.root, str(artifact), commit, 'fixture passed', ask='Does it work as you expect?')

    def late_change_survives(self, boundary):
        self.pair()
        if boundary == 'sync_item':
            lead.start_item(self.root, 'R2', actor=self.root)
        original = getattr(lead, boundary)
        def change_during_catch_up(*args, **kwargs):
            path = self.root / 'ROADMAP.md'
            path.write_text(path.read_text().replace('[ ] R3', '[x] R3'))
            lead.update(self.root, lambda g: g.update(completed_items=['R1', 'R3']))
            return original(*args, **kwargs)
        with patch.object(lead, boundary, side_effect=change_during_catch_up):
            text, token = lead.engage(self.root, mark=False, with_receipt=True)
        self.assertEqual(text, '', 'the late change was not in this output')
        lead.acknowledge_engagement(self.root, token)
        seat = lead.info(self.root)['engagements'][str(self.root)]
        self.assertNotIn('R3', seat['looked_items'])
        self.assertNotEqual(seat['looked_revision'], lead.revision(self.root))
        following, token = lead.engage(self.root, mark=False, with_receipt=True)
        self.assertIn('R3', following)
        self.assertIn('changed', following)
        lead.acknowledge_engagement(self.root, token)
        self.assertEqual(lead.engage(self.root), '')

    def test_change_arriving_during_item_sync_is_not_acknowledged_before_announcement(self):
        self.late_change_survives('sync_item')

    def test_change_arriving_during_member_catch_up_is_not_acknowledged_before_announcement(self):
        self.late_change_survives('catch_up_subjects')

    def test_single_agent_needs_no_pairing_or_sync_setup(self):
        self.assertIsNone(lead.group(self.root))
        self.assertEqual(lead.owner(self.root, 'R2'), self.root)
        with patch.object(providers, 'of', side_effect=AssertionError('secondary provider access')):
            self.assertEqual(lead.engage(self.root), '')
            self.assertEqual(board.progress_panel(self.root, 0), '')
        self.assertFalse(lead.location().exists())
        self.assertFalse((board.home() / 'items').exists())

    def test_private_plan_is_recorded_locally_and_cli_reports_no_git_commit(self):
        root = self.base / 'private-project'; root.mkdir()
        lead.git(root, 'init', '-q', '-b', 'main')
        lead.git(root, 'config', 'user.name', 'Fixture')
        lead.git(root, 'config', 'user.email', 'fixture@users.noreply.github.com')
        (root / 'work.txt').write_text('public work\n')
        initial = self.commit(root, 'Public foundation')
        (root / '.board').mkdir()
        (root / '.board/settings.json').write_text(json.dumps({'private': True}))
        (root / '.git/info/exclude').write_text('/ROADMAP.md\n/.board/\n')
        plan = PLAN + '\nPrivate plan words that must never enter Git.\n'
        (root / 'ROADMAP.md').write_text(plan)
        (root / 'work.txt').write_text('unfinished public change\n')
        lead.git(root, 'add', '--', 'work.txt')
        staged = lead.git(root, 'diff', '--cached')
        result = subprocess.run([sys.executable, '-m', 'colony', 'lead', '--commit-plan', 'Private decision words'],
                                cwd=root, capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1])))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('recorded locally', result.stdout)
        self.assertIn('no Git commit', result.stdout)
        [record] = board.read(root, 'plan.jsonl')
        self.assertEqual((record['text'], record['message'], record['revision']),
                         (plan, 'Private decision words', lead.revision(root)))
        self.assertEqual(lead.git(root, 'rev-parse', 'HEAD'), initial)
        self.assertEqual(lead.git(root, 'diff', '--cached'), staged)
        self.assertEqual(lead.git(root, 'ls-files', '--', 'ROADMAP.md', '.board'), '')
        self.assertEqual(lead.git(root, 'log', '--format=%B'), 'Public foundation')

    def test_plan_commit_carries_item_details_added_changed_and_removed(self):
        """R143: each item's full text lives in roadmap/R#.md beside the plan; the lead's plan commit carries them."""
        plain = lead.revision(self.root)
        self.assertEqual(plain, __import__('hashlib').sha256((self.root / 'ROADMAP.md').read_bytes()).hexdigest(),
                         'with no details files the revision is the roadmap\'s own hash, as before')
        folder = self.root / 'roadmap'; folder.mkdir()
        (folder / 'R2.md').write_text('The water log, in full.\n')
        (folder / 'R3.md').write_text('Reminders, in full.\n')
        (folder / 'notes.txt').write_text('not a details file\n')
        (self.root / 'file.txt').write_text('unrelated work in progress\n')
        self.assertNotEqual(lead.revision(self.root), plain, 'the details are part of the plan\'s identity')
        first = lead.commit_plan(self.root, 'Plan with details', actor=self.root)
        self.assertEqual(sorted(lead.git(self.root, 'show', '--name-only', '--format=', first).splitlines()),
                         ['roadmap/R2.md', 'roadmap/R3.md'])
        (folder / 'R2.md').write_text('The water log, revised.\n')
        (folder / 'R3.md').unlink()
        (folder / 'R4.md').write_text('Sharing, in full.\n')
        path = self.root / 'ROADMAP.md'
        path.write_text(path.read_text().replace('[ ] R2', '[~] R2'))
        second = lead.commit_plan(self.root, 'Plan moves', actor=self.root)
        self.assertEqual(lead.git(self.root, 'show', '--name-status', '--format=', second).splitlines(),
                         ['M\tROADMAP.md', 'M\troadmap/R2.md', 'D\troadmap/R3.md', 'A\troadmap/R4.md'])
        self.assertEqual(lead.git(self.root, 'show', second + ':roadmap/R2.md'), 'The water log, revised.')
        status = lead.git(self.root, 'status', '--porcelain')
        self.assertIn('file.txt', status, 'other work stays out of the plan commit')
        self.assertIn('roadmap/notes.txt', status, 'only R#.md files are details')
        self.assertNotIn('R2.md', status)

    def test_private_plan_record_keeps_item_details(self):
        (self.root / '.board/settings.json').write_text(json.dumps({'private': True}))
        (self.root / 'roadmap').mkdir()
        (self.root / 'roadmap' / 'R2.md').write_text('Private details of the water log.\n')
        self.assertIsNone(lead.commit_plan(self.root, 'Private details', actor=self.root))
        [record] = board.read(self.root, 'plan.jsonl')
        self.assertEqual(record['details'], {'R2': 'Private details of the water log.\n'})
        self.assertEqual(record['revision'], lead.revision(self.root))
        self.assertEqual(lead.git(self.root, 'rev-parse', 'HEAD'), self.initial)

    def test_private_own_plan_record_credits_only_the_previously_seen_revision(self):
        self.pair()
        lead.start_item(self.root, 'R2', actor=self.root)
        lead.engage(self.root)
        _, token = lead.engage(self.root, mark=False, with_receipt=True)
        (self.root / '.board/settings.json').write_text(json.dumps({'private': True}))
        path = self.root / 'ROADMAP.md'
        before = lead.revision(self.root)
        path.write_text(path.read_text() + '\nMy private progress.\n')
        expected = lead.revision(self.root)
        self.assertIsNone(lead.commit_plan(self.root, 'Private progress', source=self.root,
                                          before_revision=before, expected_revision=expected))
        g = lead.info(self.root)
        for value in (g['engagements'][str(self.root)], g['assignments']['R2']):
            self.assertEqual(value['looked_revision'], expected)
            self.assertEqual(value['pending_look']['token'], token)
        lead.acknowledge_engagement(self.root, token)
        self.assertEqual(lead.engage(self.root), '')
        path.write_text(path.read_text() + '\nAn unread outside change.\n')
        before = lead.revision(self.root)
        path.write_text(path.read_text() + '\nAnother own edit.\n')
        lead.commit_plan(self.root, 'Private progress again', source=self.root,
                         before_revision=before, expected_revision=lead.revision(self.root))
        self.assertIn('canonical Vision/roadmap changed', lead.engage(self.root))
        self.assertEqual(lead.git(self.root, 'rev-parse', 'HEAD'), self.initial)

    def test_model_change_waits_for_a_real_milestone_and_leaves_the_route_to_the_lead(self):
        from colony import context, hints, selection
        self.pair()
        name = console.session_name(self.root)
        old = dict(family="one", model="first", effort="high", score=55, version="v5")
        new = dict(old, family="two", model="next", score=59)
        plan = self.root / "ROADMAP.md"
        def notices():
            return [n for n in board.notes(self.root) if n.get("kind") == "model-advance"]

        console._started(name, "fp", "one", models="old fingerprint")
        with patch("colony.intelligence.candidates", return_value=[old, new]) as scores, \
                patch("colony.console.model_fingerprint", return_value="old fingerprint"):
            hints.check(self.root)  # an existing launch before the main pair was recorded
            console._started(name, "fp", "two", main=selection.pair(new))
            partial = PLAN.replace("[ ] R9", "[x] R9").replace("[ ] R2", "[x] R2")
            plan.write_text(partial)
            hints.check(self.root)
            self.assertEqual(scores.call_count, 1, "no ranking on item progress or Later closing")
            self.assertFalse(notices())
            final = partial.replace("[ ] R3", "[x] R3").replace("[ ] R4", "[x] R4")
            plan.write_text(final)
            hints.check(self.helper)
            self.assertFalse(notices())
            hints.check(self.root)
            hints.check(self.root)
            plan.write_text(partial)
            hints.check(self.root)
            plan.write_text(final)
            hints.check(self.root)
        notice, = notices()
        self.assertEqual(plan.read_text(), final)
        self.assertTrue(notice["low"] and notice["quiet"])
        self.assertNotIn(notice, context.quiet_waiting(self.root)[1])
        self.assertIn(notice, board.deliver(self.root, mark=False)[0])
        self.assertFalse(any(n.get("kind") == "model-advance" for n in board.notes(self.helper)))
        for phrase in ("M1, M2 finished", "first to next", "55 to 59", "vision", "set aside", "project evidence",
                       "update", "within your authority", "holds", "Ask before changing scope"):
            self.assertIn(phrase, notice["text"])

    def test_replanning_needs_a_meaningful_gain_on_one_scale(self):
        from colony import hints, selection
        name = console.session_name(self.root)
        base = dict(family="one", model="first", effort="high", score=55, version="v5")
        state = {}
        def check(point, other=()):
            console._started(name, "fp", point["family"], main=selection.pair(point))
            with patch("colony.intelligence.candidates", return_value=[point, *other]):
                hints._advance(self.root, state, ["M2"])
            return len([n for n in board.notes(self.root) if n.get("kind") == "model-advance"])

        self.assertEqual(check(base), 0)
        self.assertEqual(check(dict(base, model="minor", score=57)), 0)
        self.assertEqual(check(dict(base, model="unknown", score=72, version=None)), 0)
        self.assertEqual(check(dict(base, model="major", score=58)), 1, "small gains accumulate")
        self.assertEqual(check(base), 1)
        self.assertEqual(check(dict(base, model="major", effort="max", score=62)), 1)
        self.assertEqual(check(dict(base, model="changed-scale", version="v6", score=85)), 1)
        self.assertEqual(check(dict(base, model="latest", version="v7", score=63),
                               [dict(base, model="changed-scale", version="v7", score=59)]), 2)

    def test_a_finished_milestone_tells_the_plans_shape_hints_to_the_lead_only(self):
        from colony import hints
        self.pair()
        later = PLAN.replace('- [ ] R9 Experiments', '- [x] R9 Experiments\n- [x] R10 a\n- [x] R11 b')
        (self.root / 'ROADMAP.md').write_text(later)
        for member in (self.root, self.helper):
            hints.check(member)                                    # the first look: what had finished isn't news
        (self.root / 'ROADMAP.md').write_text(later.replace('- [ ] R4 Sharing', '- [x] R4 Sharing'))
        for member in (self.helper, self.root, self.helper):
            hints.check(member)
        told = lambda member: [n['text'] for n in board.notes(member) if 'Shape hints' in n['text']]
        self.assertEqual(told(self.helper), [], 'a judgement on the plan is not put to a helper')
        self.assertEqual(len(told(self.root)), 1)
        self.assertIn('later-done:M9', told(self.root)[0])
        with patch.dict(os.environ, {'COLONY_PROJECT': str(self.helper)}), patch('sys.stderr', io.StringIO()) as err:
            self.assertEqual(cli.main(['hint', 'keep', 'later-done:M9', 'mine to say']), 1)
        self.assertIn('Only garden', err.getvalue())
        hints.keep(self.root, 'later-done:M9', 'Later keeps what was set aside and then done')
        self.assertEqual(hints.open_hints(self.helper), [], 'every member reads the judgements kept beside the plan')

    def test_the_lead_starting_its_own_item_is_sent_no_helper_brief(self):
        # Nov 27 (dev report): a lead's own item --start sent it "You own only R19 ... Propose plan changes to" itself
        self.pair()
        brief = lambda member: [n['text'] for n in board.notes(member) if 'You own only' in n['text']]
        lead.start_item(self.root, 'R2', actor=self.root)
        self.assertEqual(brief(self.root), [], 'the lead owns the plan; it is no helper')
        self.helper_job('R3')
        self.assertEqual(len(brief(self.helper)), 1, 'a helper still gets its brief')
        self.assertIn('Propose plan changes to garden', brief(self.helper)[0])

    def test_a_lead_refused_an_unrecorded_commit_is_told_its_own_way_to_record_it(self):
        # Nov 27 (dev report): the refusal named only the helper's steps (item --start, --handback, --integrate), and a
        # lead presenting its own committed work took them, flipping its finished item back to [~] to start it
        self.pair()
        c = progress.define(self.root, 'M1', 'Water log works', 'R2 works', items=['R2'])
        progress.start(self.root, c['id'], source=self.root)
        path = self.root / 'ROADMAP.md'
        path.write_text(path.read_text().replace('[ ] R2', '[x] R2'))
        commit = self.commit(self.root, 'Built water log')
        artifact = self.base / 'deliverable.txt'
        artifact.write_text('A completed water log')
        (self.root / 'later.txt').write_text('a later change')
        head = self.commit(self.root, 'A later change')
        with self.assertRaises(ValueError) as refused:              # not what its checkout holds: turned back
            progress.ready(self.root, str(artifact), commit, 'fixture passed', actor=self.root)
        said = str(refused.exception)
        self.assertIn(f'HEAD {head}', said)
        self.assertNotIn('--tested', said)
        self.assertNotIn('--handback', said, 'no helper holds an item in it')
        lead.git(self.root, '-c', 'core.hooksPath=/dev/null', 'reset', '-q', '--hard', commit)
        self.assertNotEqual(head, commit)
        with patch.object(lead, 'git', return_value=commit + '\n' + commit[:7] + 'f' * 33):
            with self.assertRaisesRegex(ValueError, 'ambiguous'):
                progress.ready(self.root, str(artifact), commit[:7], 'fixture passed', actor=self.root)
        ready = progress.ready(self.root, str(artifact), commit[:7], 'fixture passed', actor=self.root)
        self.assertEqual((ready['state'], ready['candidate']['commit']), ('accepted', commit),
                         "the lead's own work, as its checkout holds it: recorded as it is presented (Dec 9 cleaning reading)")
        self.assertEqual(lead.info(self.root)['integrated'], commit)
        # a helper's item keeps the helper's steps
        lead.assign(self.root, 'R3', self.helper, actor=self.root)
        d = progress.define(self.root, 'M1', 'Reminders work', 'R3 works', items=['R3'])
        progress.start(self.root, d['id'], source=self.root)
        path.write_text(path.read_text().replace('[ ] R3', '[x] R3'))
        later = self.commit(self.root, 'Reminders')
        with self.assertRaisesRegex(ValueError, r'colony item R3 --start, then --handback'):
            progress.ready(self.root, str(artifact), later, 'fixture passed', actor=self.root)

    def test_review_of_separate_work_pins_its_commit_in_the_report_without_integrating_it(self):
        self.pair()
        c = progress.define(self.root, 'M1', 'Review estimates', 'Report checked', items=['R2'], mode='check-in')
        progress.start(self.root, c['id'], source=self.root)
        work = self.base / 'estimate'
        lead.git(self.root, 'worktree', 'add', '-b', 'estimate', str(work))
        (work / 'private.txt').write_text('Daily totals')
        reviewed = self.commit(work, 'Estimate')
        plan = self.root / 'ROADMAP.md'
        plan.write_text(PLAN.replace('[ ] R2', '[?] R2'))
        report = self.root / 'estimate.md'
        report.write_text('Reviewed ' + reviewed)
        revision = self.commit(self.root, 'Review estimates')
        with self.assertRaises(ValueError) as refused:
            progress.ready(self.root, str(report), reviewed, 'Checked totals', actor=self.root)
        self.assertIn('--ready FILE --commit REPORT_COMMIT', str(refused.exception))
        self.assertNotIn('--tested', str(refused.exception))
        self.assertEqual(lead.info(self.root)['integrated'], self.initial)
        shown = progress.ready(self.root, str(report), revision, 'Checked totals', actor=self.root,
                               ask='Are the estimates useful?')
        self.assertEqual(shown['candidate']['commit'], revision)
        self.assertFalse(shown['candidate']['deployed'])
        self.assertFalse(lead.info(self.root).get('deployed_commit'))
        self.assertFalse(lead.contains(self.root, revision, reviewed))
        self.assertIsNone(progress.stale(self.root, shown))
        report.write_text('Changed revision')
        self.assertTrue(progress.stale(self.root, shown))

    def test_a_url_version_is_told_how_to_record_its_deployment_and_that_alone_records_it(self):
        # Dec 8 (dev report): the refusal named no command, and lead --deployed without --tested recorded nothing and
        # said nothing; a lead spent six calls and read two files to find the one call that worked
        self.pair()
        c = progress.define(self.root, 'M1', 'Water log works', 'R2 works', items=['R2'])
        progress.start(self.root, c['id'], source=self.root)
        path = self.root / 'ROADMAP.md'
        path.write_text(path.read_text().replace('[ ] R2', '[x] R2'))
        commit = self.commit(self.root, 'Built water log')
        lead.tested(self.root, commit, 'fixture passed', actor=self.root)
        url = 'https://example.invalid/app'
        self.assertEqual(lead.deployed(self.root, actor=self.root), commit)       # alone, it records the receipt
        lead.update(self.root, lambda g: g.pop('deployed_commit'))
        with self.assertRaisesRegex(ValueError, 'Add --deployed'):
            progress.ready(self.root, url, commit, 'fixture passed', actor=self.root)
        ok = MagicMock(status=200); ok.__enter__.return_value = ok
        with patch.object(progress.urllib.request, 'urlopen', return_value=ok):
            ready = progress.ready(self.root, url, commit, 'fixture passed', deployed=True, actor=self.root)
        self.assertEqual(ready['candidate']['commit'], commit)
        self.assertEqual(lead.info(self.root)['deployed_commit'], commit,
                         "the lead's --deployed records what colony lead --deployed would (Dec 9 cleaning reading)")
        with self.assertRaisesRegex(ValueError, 'Only .*the lead'):
            lead.deployed(self.root, actor=self.helper)

    def test_a_file_shown_with_deployed_records_the_receipt_and_is_not_stale_at_once(self):
        # Dec 16 (dev report): a local review linking a deployed board, shown with --deployed, was accepted, then read
        # as changed the moment it was shown: only a URL recorded the receipt, while stale() checked it for either
        self.pair()
        c = progress.define(self.root, 'M1', 'Water log works', 'R2 works', items=['R2'])
        progress.start(self.root, c['id'], source=self.root)
        path = self.root / 'ROADMAP.md'
        path.write_text(path.read_text().replace('[ ] R2', '[?] R2'))
        commit = self.commit(self.root, 'Built water log')
        lead.tested(self.root, commit, 'fixture passed', actor=self.root)
        artifact = self.base / 'review.html'
        artifact.write_text('<a href="https://example.invalid/board">the deployed board</a>')
        shown = progress.ready(self.root, str(artifact), commit, 'fixture passed', deployed=True, actor=self.root,
                               ask='Does the board show the water log?')
        self.assertEqual(lead.info(self.root)['deployed_commit'], commit)
        self.assertIsNone(progress.stale(self.root, shown))

    def test_one_plan_owner_inheritance_and_generation(self):
        self.pair()
        active = lead.start_item(self.root, 'R2', actor=self.root)
        lead.assign(self.root, 'R3', self.root, actor=self.root)
        (self.helper / 'ROADMAP.md').write_text('stale unrelated branch plan')
        self.assertEqual(board.roadmap(self.helper), board.roadmap(self.root))
        with self.assertRaisesRegex(ValueError, 'Only garden'):
            vision.save(self.helper, 'An unapproved helper vision', how='conversation', words='Yes', context='Agreed in conversation.')
        g = lead.switch(self.root, self.helper)
        self.assertEqual(g['lead'], str(self.root))
        lead.finish_handoff(self.root, g['generation'])
        self.assertEqual(lead.owner(self.root, 'R2'), self.helper)
        self.assertEqual(lead.owner(self.root, 'R3'), self.root)
        self.assertEqual(lead.info(self.root)['assignments']['R2']['owner'], str(self.helper))
        self.assertEqual(lead.info(self.root)['assignments']['R2']['workspace'], active['workspace'])
        with self.assertRaisesRegex(ValueError, 'lead changed'):
            lead.update(self.root, lambda g: g.update(lead=str(self.root)), generation=0)
        self.assertEqual(lead.plan_path(self.helper), self.root / 'ROADMAP.md')

    def test_engagement_commits_dirty_helper_and_uses_only_tested_revision(self):
        self.pair(); job = self.helper_job(); work = Path(job['workspace'])
        self.assertFalse((work / 'ROADMAP.md').exists())
        (work / 'new.txt').write_text('unfinished work preserved')
        (self.root / 'safe.txt').write_text('completed lead work')
        tested = self.commit(self.root, 'Completed safe work')
        lead.tested(self.root, tested, 'fixture passed')
        (self.root / 'untested.txt').write_text('unfinished lead work')
        untested = self.commit(self.root, 'Still in progress')
        with patch.dict(os.environ, COLONY_PROJECT=str(self.helper)):
            self.assertEqual(board.root_of(work), self.helper)
        note = lead.engage(self.helper)
        self.assertIn('Completed safe work', note)
        self.assertNotIn('Still in progress', note)
        self.assertTrue((work / 'new.txt').exists())
        self.assertTrue((work / 'safe.txt').exists())
        self.assertFalse((work / 'untested.txt').exists())
        self.assertIn('Checkpoint R2', lead.git(work, 'log', '--format=%s'))
        self.assertIn('Colony-Agent: ' + self.helper.name, lead.git(work, 'log', '--format=%B'))
        self.assertEqual(lead.engage(self.helper), '')
        self.assertNotEqual(tested, untested)

    def test_engagement_retry_keeps_item_catch_up_until_output_receipt(self):
        self.pair(); job = self.helper_job()
        (self.root / 'safe.txt').write_text('completed lead work')
        target = self.commit(self.root, 'Completed safe work')
        lead.tested(self.root, target, 'passed')
        first = lead.engage(self.helper, mark=False)
        self.assertIn('Completed safe work', first)
        self.assertEqual(lead.info(self.root)['assignments']['R2']['looked_at'], job['base'])
        second, token = lead.engage(self.helper, mark=False, with_receipt=True)
        self.assertIn('Completed safe work', second)
        lead.acknowledge_engagement(self.helper, token)
        self.assertEqual(lead.engage(self.helper), '')

    def test_checkpoint_command_does_not_notify_its_own_console(self):
        self.pair()
        c = progress.define(self.root, 'M1', 'Water log works', 'R2 works', items=['R2'], actor=self.root)
        before = board.notes(self.root)
        progress.start(self.root, c['id'], actor=self.root, source=self.root)
        self.assertEqual(board.notes(self.root), before)
        self.assertEqual(progress.current(self.root)['state'], 'active')
        # Starting from the board or an outside terminal still engages the lead.
        progress.define(self.root, 'M2', 'Sharing works', 'R4 works', items=['R4'], actor=self.root)
        lead.update(self.root, lambda g: g.update(active_checkpoint=None))
        progress.start(self.root, 'M2-R4', actor=self.root)
        self.assertEqual(len(board.notes(self.root)), len(before) + 1)

    def test_own_approval_keeps_history_without_echoing_note_or_plan(self):
        c = self.completed_candidate()
        lead.start_item(self.root, 'R2', actor=self.root)
        lead.engage(self.root)
        _, token = lead.engage(self.root, mark=False, with_receipt=True)
        before = lead.info(self.root)
        notes = board.notes(self.root)
        lead_revision = before['engagements'][str(self.root)]['looked_revision']
        progress.decide(self.root, c['candidate']['id'], 'approve', text='Yes, this works.', source=self.root)
        g = lead.info(self.root)
        self.assertEqual(board.notes(self.root), notes)
        self.assertEqual(g['checkpoints'][0]['decision'], 'Yes, this works.')
        self.assertEqual(g['checkpoints'][0]['state'], 'accepted')
        self.assertNotEqual(lead.revision(self.root), lead_revision)
        for value in (g['engagements'][str(self.root)], g['assignments']['R2']):
            self.assertEqual(value['looked_revision'], lead.revision(self.root))
            self.assertEqual(value['pending_look']['token'], token)
        self.assertEqual(g['engagements'][str(self.root)]['looked_at'], before['engagements'][str(self.root)]['looked_at'])
        lead.acknowledge_engagement(self.root, token)
        self.assertEqual(lead.engage(self.root), '')
        (self.helper / '.board' / 'settings.json').write_text(json.dumps(dict(workdir=str(self.root))))
        self.assertIn('canonical plan changed', lead.engage(self.helper))

    def test_outside_approval_reaches_lead_in_the_persons_words_and_the_work_carries_on(self):
        c = self.completed_candidate()
        lead.engage(self.root)
        before = len(board.notes(self.root))
        progress.decide(self.root, c['candidate']['id'], 'approve', text='Approved on the board.')
        [note] = board.notes(self.root)[before:]
        self.assertEqual(note['author'], 'person')
        # Nov 26: an approval with no version named for after it stopped a project with work left, and nothing asked
        # the person what came next, so it read as finished; the roadmap toward the vision now carries on by itself
        self.assertFalse(note.get('quiet'), 'the lead is woken to plan its next version')
        self.assertIn('Their words: Approved on the board.', note['text'])
        # colony's own sentence, in a note from the person, says it is colony's: unmarked, it read as their words
        self.assertIn('(Colony, not the person: the roadmap toward the vision is the standing goal, so carry on', note['text'])
        self.assertIn('colony progress --define', note['text'])
        self.assertIn('ask the person what comes next', note['text'])
        self.assertIsNone(progress.current(self.root))
        self.assertIsNone(board.paused(self.root))
        self.assertIn('canonical plan changed', lead.engage(self.root))

    def test_next_turn_approval_without_a_comment_remains_in_the_persons_queue(self):
        c = self.completed_candidate()
        progress.decide(self.root, c['candidate']['id'], 'approve', low=True)
        [note] = board.left_answers(self.root)
        self.assertEqual(note['author'], 'colony')
        self.assertTrue(board.send_now(self.root, note['id']))

    def test_the_person_may_pause_after_a_version_and_the_lead_hears_it_quietly(self):
        c = self.completed_candidate()
        before = len(board.notes(self.root))
        progress.decide(self.root, c['candidate']['id'], 'approve', next_checkpoint=progress.PAUSE)
        [note] = board.notes(self.root)[before:]
        self.assertEqual(note['author'], 'colony')
        self.assertTrue(note['quiet'])
        self.assertIn('chose to pause after this version, so the project is paused here', note['text'])
        self.assertNotIn('carry on', note['text'])
        self.assertEqual(lead.info(self.root)['checkpoints'][0]['state'], 'accepted')
        self.assertIsNone(progress.current(self.root))
        # the person's own pause, which the idle carry-on wake honours; a default approval leaves the project unpaused
        self.assertEqual(board.paused(self.root)['by'], 'person')
        from colony import carryon
        self.assertFalse(carryon.wanted(self.root))

    def test_corrections_never_pause_however_after_approval_is_set(self):
        # a review, Nov 27: the form's one "After approval" choice went with Request corrections too, and paused the project
        c = self.completed_candidate()
        progress.decide(self.root, c['candidate']['id'], 'changes', text='The preview hides who gets it.',
                        next_checkpoint=progress.PAUSE)
        self.assertEqual(lead.info(self.root)['checkpoints'][0]['state'], 'corrections')
        self.assertIsNone(board.paused(self.root), 'corrections go on to be built')

    def test_own_approval_and_next_version_do_not_send_two_self_notices(self):
        c = self.completed_candidate()
        following = progress.define(self.root, 'M2', 'Sharing works', 'R4 works', items=['R4'])
        before = board.notes(self.root)
        progress.decide(self.root, c['candidate']['id'], 'approve', next_checkpoint=following['id'], source=self.root)
        self.assertEqual(board.notes(self.root), before)
        self.assertEqual(progress.current(self.root)['id'], following['id'])
        self.assertEqual(progress.current(self.root)['state'], 'active')

    def test_approval_during_handoff_leaves_plan_and_review_intact(self):
        c = self.completed_candidate()
        plan, head = (self.root / 'ROADMAP.md').read_bytes(), lead.git(self.root, 'rev-parse', 'HEAD')
        lead.switch(self.root, self.helper)
        with self.assertRaisesRegex(ValueError, 'handoff'):
            progress.decide(self.root, c['candidate']['id'], 'approve', text='Yes.')
        self.assertEqual((self.root / 'ROADMAP.md').read_bytes(), plan)
        self.assertEqual(lead.git(self.root, 'rev-parse', 'HEAD'), head)
        self.assertEqual(progress.current(self.root)['state'], 'review')
        lead.finish_handoff(self.root, lead.info(self.root)['generation'])
        progress.decide(self.root, c['candidate']['id'], 'approve', text='Yes.')
        self.assertEqual(lead.info(self.root)['checkpoints'][0]['state'], 'accepted')
        self.assertEqual(board.items(board.roadmap(self.root))['R2']['state'], 'done')
        self.assertTrue(lead.clean(self.root))

    def test_lead_change_during_approval_leaves_plan_untouched(self):
        c = self.completed_candidate()
        plan, head = (self.root / 'ROADMAP.md').read_bytes(), lead.git(self.root, 'rev-parse', 'HEAD')
        real = progress.artifact_identity
        def meanwhile(artifact, root=None):
            lead.update(self.root, lambda g: g.update(generation=g['generation'] + 1))
            return real(artifact, root)
        with patch.object(progress, 'artifact_identity', side_effect=meanwhile):
            with self.assertRaisesRegex(ValueError, 'lead changed'):
                progress.decide(self.root, c['candidate']['id'], 'approve')
        self.assertEqual((self.root / 'ROADMAP.md').read_bytes(), plan)
        self.assertEqual(lead.git(self.root, 'rev-parse', 'HEAD'), head)
        self.assertEqual(progress.current(self.root)['state'], 'review')

    def test_default_version_never_takes_later_or_unnumbered_items(self):
        (self.root / 'ROADMAP.md').write_text(
            '# Roadmap\n\n## Vision\nA usable garden.\n\n'
            '## M1 — Useful version\n- [x] R1 Foundation\n- [ ] R2 Water log\n### Later\n- [ ] R5 Someday\n\n'
            '## Ideas\n- [ ] R6 Maybe\n\n'
            '## M2 — Complete version\n- [ ] R4 Sharing\n\n## Later\n- [ ] R7 Eventually\n')
        self.assertEqual(progress.define(self.root, 'M1', 'Water log', 'It works')['items'], ['R2'])
        self.assertEqual(progress.define(self.root, 'M2', 'Sharing', 'It works')['items'], ['R4'])

    def test_progress_cli_suppresses_only_the_matching_consoles_correction_receipt(self):
        c = self.completed_candidate()
        for seat, expected in ((console.session_name(self.root), 0), (console.session_name(self.helper), 1), ('', 1)):
            with self.subTest(seat=seat):
                before = len(board.notes(self.root))
                with (patch.object(board, 'root_of', return_value=self.root),
                      patch.dict(os.environ, COLONY_CONSOLE=seat),
                      patch.object(continuation, 'tick'), redirect_stdout(io.StringIO())):
                    self.assertEqual(cli.main(['progress', '--changes', c['candidate']['id'], '--text', 'Fix the wording.']), 0)
                self.assertEqual(len(board.notes(self.root)), before + expected)
                if expected:
                    self.assertEqual(board.notes(self.root)[-1]['author'], 'person')
                    self.assertNotIn('quiet', board.notes(self.root)[-1], 'corrections wake the lead')
                self.assertEqual(progress.current(self.root)['decision'], 'Fix the wording.')
                progress.start(self.root, c['id'], source=self.root)
                c = progress.ready(self.root, c['candidate']['artifact'], c['candidate']['commit'], 'fixture passed', ask='Does it work as you expect?')

    def test_progress_reports_the_current_hold_after_the_last_checkpoint(self):
        self.pair()
        lead.update(self.root, lambda g: g['goals'].__setitem__(str(self.root), {'hold': 'blocking decision'}))
        with patch.object(board, 'root_of', return_value=self.root), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(['progress']), 0)
        report = json.loads(out.getvalue())
        self.assertIsNone(report['current'])
        self.assertEqual(report['continuation']['hold'], 'no bounded version selected')
        self.assertEqual(continuation.status(self.root)['hold'], 'blocking decision')

    def test_progress_explains_an_unparsed_dependency_and_the_actual_wait(self):
        self.pair()
        version = progress.define(self.root, 'M1', 'Reminders are ready', 'Check R3', items=['R3'])
        progress.start(self.root, version['id'], source=self.root)

        def report(tag, state=' '):
            (self.root / 'ROADMAP.md').write_text(PLAN.replace('[ ] R3 Reminders (after R1)', f'[{state}] R3 Reminders {tag}'))
            with (patch.object(board, 'root_of', return_value=self.root), patch.object(continuation, 'tick'),
                  patch.object(providers, 'of', return_value=providers.get('claude')), redirect_stdout(io.StringIO()) as out):
                self.assertEqual(cli.main(['progress']), 0)
            return json.loads(out.getvalue())

        bad = '(after R1; before the planting season)'
        data = report(bad)
        self.assertIn('R3: unparsed', data['dependency_warnings'][0])
        self.assertIn('R2 (by list order)', data['dependency_warnings'][0])
        self.assertEqual(data['continuation']['hold'], 'R3 waits for R2 by list order')
        started = report(bad, '~')
        self.assertIn('predecessors: none', started['dependency_warnings'][0])
        self.assertIsNone(started['continuation']['hold'])
        named = report('(after R1, R2) (piece: watering)')
        self.assertNotIn('dependency_warnings', named)
        self.assertEqual(named['continuation']['hold'], 'R3 waits for R2')
        fixed = report('(after R1) before the planting season')
        self.assertNotIn('dependency_warnings', fixed)
        self.assertIsNone(fixed['continuation']['hold'])

    def test_progress_identifies_a_finished_goal_from_an_earlier_checkpoint(self):
        self.pair()
        next_version = progress.define(self.root, 'M1', 'Reminders are ready', 'Check R3', items=['R3'])
        progress.start(self.root, next_version['id'], source=self.root)
        previous = {'checkpoint': 'M1-R2', 'run': 1, 'role': 'lead'}
        saved = dict(scope=previous, completed_scope=previous, last_status='complete', objective='Build the water log',
                     paused_by='waiting for integration/deployment and review evidence')
        lead.update(self.root, lambda g: g['goals'].__setitem__(str(self.root), saved))
        with (patch.object(board, 'root_of', return_value=self.root), patch.object(continuation, 'tick'),
              patch.object(providers, 'of', return_value=providers.get('codex')),
              redirect_stdout(io.StringIO()) as out):
            self.assertEqual(cli.main(['progress']), 0)
        report = json.loads(out.getvalue())
        self.assertEqual(report['current']['id'], next_version['id'])
        self.assertEqual(report['continuation'], {'hold': progress.hold(self.root, self.root)})
        self.assertEqual(report['previous_continuation'], saved)
        self.assertEqual(continuation.status(self.root), saved)

    def test_progress_pause_on_a_wake_based_provider_reports_its_own_checkpoint(self):
        self.pair()
        version = progress.define(self.root, 'M1', 'Reminders are ready', 'Check R3', items=['R3'])
        progress.start(self.root, version['id'], source=self.root)
        native = dict(scope={'checkpoint': 'M1-R2', 'run': 1, 'role': 'lead'}, thread='old-thread',
                      last_status='paused', objective='Build the water log', paused_by='context refresh')
        lead.update(self.root, lambda g: g['goals'].__setitem__(str(self.root), dict(native, wake='current-wake')))
        with (patch.object(board, 'root_of', return_value=self.root),
              patch.object(providers, 'of', return_value=providers.get('claude')),
              patch.object(console, 'type_into') as sent, redirect_stdout(io.StringIO()) as out):
            self.assertEqual(cli.main(['progress', '--pause', '--text', 'waiting for the delivery']), 0)
        report = json.loads(out.getvalue())
        self.assertEqual(report['continuation']['scope']['checkpoint'], version['id'])
        self.assertIn('Reminders are ready', report['continuation']['objective'])
        self.assertIn('waiting for the delivery', report['continuation']['hold'])
        self.assertNotIn('wake', report['continuation'])
        self.assertEqual(report['previous_continuation'], native)
        self.assertEqual(continuation.status(self.root)['thread'], 'old-thread')
        sent.assert_not_called()

    def test_parallel_advice_only_on_existing_lead_turns_and_once_for_the_same_options(self):
        from colony import carryon, lessons
        path = self.root / 'ROADMAP.md'
        path.write_text(PLAN.replace('## M2', """- [ ] R5 Delivery (after R1)
- [ ] R6 Compost (after R1)
- [ ] R7 Shed (after R5)
- [ ] R8 Tools (after R1)
- [ ] R10 Soil. On hold: frost (after R1)
- [ ] R11 Plants (after R1)

## M2"""))
        c = progress.define(self.root, 'M1', 'Garden', 'Delivered', items=['R2', 'R3'])
        board.add_gate(self.root, 'Which tools?', item='R8')
        lessons.new_window(self.root)
        with (patch.object(board, 'root_of', return_value=self.root), patch.object(continuation, 'tick'),
              patch('colony.work.of') as work, patch.object(console, 'type_into') as sent,
              patch('colony.cores.headroom', return_value='spare test capacity') as room,
              redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err):
            work.return_value.helper_items = {'R2', 'R6'}
            lead.update(self.root, lambda g: g['checkpoints'].append(dict(id='other', state='review', items=['R11'])))
            self.assertEqual(cli.main(['progress', '--start', c['id']]), 0)
            self.assertEqual(json.loads(out.getvalue())['current']['items'], ['R2', 'R3'])
            message = err.getvalue()
            self.assertIn('spare test capacity', message)
            self.assertIn('in scope (R3)', message)
            self.assertIn('Outside this checkpoint (R5)', message)
            self.assertIn('already authorized', message)
            for item in ('R2', 'R4', 'R6', 'R7', 'R8', 'R9', 'R10', 'R11'):
                self.assertNotIn(item, message)
            room.return_value = 'more capacity'
            self.assertFalse(carryon.parallel_advice(self.root))
            path.write_text(path.read_text().replace('## M2', '- [ ] R12 New (after R1)\n## M2'))
            self.assertIn('R12', carryon.parallel_advice(self.root))
            self.assertEqual(progress.current(self.root)['items'], ['R2', 'R3'])
            sent.assert_not_called()

    def test_a_checkpoint_that_can_only_wait_names_what_else_is_free(self):
        # Praxis R3 (md08aacd8): the last item of a checkpoint on hold for another project, twenty others free, nothing said
        from colony import carryon, lessons
        path = self.root / 'ROADMAP.md'
        path.write_text(PLAN.replace('## M2', '- [ ] R5 Delivery (after R1)\n\n## M2'))
        c = progress.define(self.root, 'M1', 'Garden', 'Delivered', items=['R2'])
        progress.start(self.root, c['id'], source=self.root)
        lessons.new_window(self.root)
        with patch('colony.cores.headroom', return_value='room'):
            self.assertFalse('on hold' in carryon.parallel_advice(self.root))
            path.write_text(re.sub(r'(?m)^(- \[.\] R2 [^\n(]*)', r'\1. On hold: the other project ', path.read_text()))
            said = carryon.parallel_advice(self.root)
            self.assertIn('Every open item in this checkpoint is on hold', said)
            self.assertIn('R5', said)
            self.assertNotIn('R2', said)
            self.assertFalse(carryon.parallel_advice(self.root), 'once for the same options')
            progress.pause(self.root, True)
            lessons.new_window(self.root)
            self.assertFalse(carryon.parallel_advice(self.root), 'a pause stays a pause')

    def test_parallel_prompt_respects_stops_and_survives_missing_capacity_data(self):
        from colony import carryon, lessons
        c = progress.define(self.root, 'M1', 'Garden', 'Delivered', items=['R2', 'R3'])
        progress.start(self.root, c['id'], source=self.root)
        lessons.new_window(self.root)
        with patch('colony.cores.headroom', return_value='room') as room:
            with patch('colony.work.held', return_value='Throttle'):
                self.assertFalse(carryon.parallel_advice(self.root))
            progress.pause(self.root, True)
            self.assertFalse(carryon.parallel_advice(self.root))
            progress.pause(self.root, False)
            room.side_effect = OSError('unavailable')
            self.assertFalse(carryon.parallel_advice(self.root))
            room.side_effect = None
            room.return_value = ''
            self.assertFalse(carryon.parallel_advice(self.root))
            room.return_value = 'room'
            with (patch.object(board, 'root_of', return_value=self.root), patch('colony.context.register', return_value=True),
                  patch.object(cli, '_take'), patch('sys.stdin', io.StringIO('{}')), redirect_stdout(io.StringIO()) as out):
                self.assertEqual(cli.main(['notes', '--deliver']), 0)
            self.assertIn('in scope (R2, R3)', out.getvalue())
            self.assertNotIn('Outside this checkpoint', out.getvalue())
            self.assertFalse(carryon.parallel_advice(self.root))

    def test_lead_pause_surfaces_same_milestone_options_once_without_changing_scope(self):
        path = self.root / 'ROADMAP.md'
        path.write_text(PLAN.replace('## M2', '''- [ ] R5 Delivery (after R1)
- [ ] R6 Compost (after R1)
- [ ] R7 Shed (after R5)
- [ ] R8 Tools (after R1)
- [ ] R10 Soil (after R1)
- [ ] R11 Plants (after R1)
- [ ] R12 Bulbs (after R1)

## M2'''))
        scope = ['R5', 'R2', 'R3']
        c = progress.define(self.root, 'M1', 'Garden', 'Delivered', items=scope)
        progress.start(self.root, c['id'], source=self.root)
        path.write_text(path.read_text().replace('[ ] R2', '[x] R2').replace('[ ] R3', '[x] R3')
                        .replace('[ ] R5 Delivery', '[~] R5 Delivery. On hold: waiting for supplier')
                        .replace('R10 Soil', 'R10 Soil. On hold: frost'))
        board.add_gate(self.root, 'Which tools?', item='R8')
        lead.update(self.root, lambda g: g['checkpoints'].append(dict(id='other', state='review', items=['R12'])))

        def pause():
            with (patch.object(board, 'root_of', return_value=self.root), patch.object(continuation, 'tick'),
                  patch('colony.work.of') as work, patch.object(console, 'type_into') as sent,
                  redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err):
                work.return_value.helper_items = {'R11'}
                self.assertEqual(cli.main(['progress', '--pause', '--text', 'waiting for supplier']), 0)
                sent.assert_not_called()
            self.assertEqual(json.loads(out.getvalue())['current']['items'], scope)
            return err.getvalue()

        message = pause()
        self.assertIn('R6', message)
        self.assertIn('--define M1 --items R5,R2,R3,', message)
        self.assertIn('--words', message)
        self.assertIn('approved', message)
        for other in ('R4', 'R7', 'R8', 'R9', 'R10', 'R11', 'R12'):
            self.assertNotIn(other, message)
        self.assertEqual(pause(), '')
        self.assertIn('waiting for supplier', progress.hold(self.root, self.root))
        self.assertEqual(progress.current(self.root)['items'], scope)
        self.assertEqual(len(lead.info(self.root)['checkpoints']), 2)

        progress.pause(self.root, False)
        with patch('colony.work.held', return_value='usage pause'):
            self.assertEqual(pause(), '')
        progress.pause(self.root, True)
        self.assertEqual(pause(), '')
        self.assertEqual(progress.hold(self.root, self.root), 'person paused')

    def test_quiet_mail_can_be_delivered_with_the_next_goal_turn(self):
        with (patch.object(console, 'running', return_value=True), patch.object(console, 'snapshot', return_value={'state': 'idle'}),
              patch.object(console, 'drafting', return_value=False), patch.object(console, 'attached', return_value=False),
              patch('colony.mail.inbox') as inbox):
            inbox.return_value = [{'delivered_at': None, 'quiet': True}]
            self.assertTrue(continuation.safe_arm(self.root))
            inbox.return_value.append({'delivered_at': None})
            self.assertFalse(continuation.safe_arm(self.root))

    def test_mail_judged_to_wait_for_the_next_turn_does_not_hold_the_goal_that_starts_it(self):
        # Dec 16, a project's report: a letter held for the next turn and the goal waiting on it each waited on the other
        with (patch.object(console, 'running', return_value=True), patch.object(console, 'snapshot', return_value={'state': 'idle'}),
              patch.object(console, 'drafting', return_value=False), patch.object(console, 'attached', return_value=False),
              patch('colony.mail.inbox', return_value=[{'id': 'm1', 'delivered_at': None}]),
              patch('colony.mail.verdicts') as verdicts):
            verdicts.return_value = {}
            self.assertFalse(continuation.safe_arm(self.root))                 # its verdict still on its way
            verdicts.return_value = {'m1': {'of': 'm1', 'wake': True}}
            self.assertFalse(continuation.safe_arm(self.root))                 # it starts a turn of its own first
            verdicts.return_value = {'m1': {'of': 'm1', 'wake': False}}
            self.assertTrue(continuation.safe_arm(self.root))                  # it waits for a later turn, not the goal

    def test_a_projects_other_agent_folds_back_into_it_leaving_one_agent(self):
        # Nov 24: the person asked for each project's per-program copy folded back in, one agent per project (R189)
        self.pair()
        lead.assign(self.root, 'R3', self.helper, actor=self.root)
        with self.assertRaisesRegex(ValueError, 'does not fold'):
            lead.fold(self.root, self.root, actor=self.root)
        with self.assertRaises(ValueError):
            lead.fold(self.root, self.helper, actor=self.helper)                  # the lead folds, no one else
        self.helper_job('R2')
        with self.assertRaisesRegex(ValueError, 'R2 in flight'):
            lead.fold(self.root, self.helper, actor=self.root)
        lead.update(self.root, lambda g: g['assignments']['R2'].update(state='integrated'))
        with patch.object(console, 'snapshot', return_value={'state': 'working', 'lines': []}):
            with self.assertRaisesRegex(ValueError, 'at work'):
                lead.fold(self.root, self.helper, actor=self.root)
        notes = len(board.notes(self.root))
        g = lead.fold(self.root, self.helper, actor=self.root)
        self.assertEqual(g['members'], [str(self.root.resolve())])
        self.assertNotIn('R3', g['owners'], "its items are the lead's again")
        self.assertNotIn(str(self.helper.resolve()), g.get('engagements', {}))
        self.assertEqual(lead.owner(self.root, 'R3'), self.root.resolve())
        self.assertNotIn(self.helper, board.projects())
        self.assertIn(str(self.helper), board.archived_off(), 'on the Archived shelf, to bring back')
        [note] = board.notes(self.root)[notes:]
        self.assertIn('folded back into garden', note['text'])
        self.assertIn('the items it owned are yours: R2, R3', note['text'])
        self.assertFalse(note.get('quiet'))

    def test_the_leads_own_plan_commit_does_not_come_back_to_it_as_a_changed_plan(self):
        # Nov 24: each of a lead's colony lead --commit-plan runs came back to it as an engagement catch-up
        self.pair()
        lead.engage(self.root)
        self.assertEqual(lead.engage(self.root), '')
        path = self.root / 'ROADMAP.md'
        path.write_text(path.read_text() + '\nMy own progress note.\n')
        lead.commit_plan(self.root, 'Record own progress', actor=self.root)
        self.assertEqual(lead.engage(self.root), '', 'what it committed itself it knows')
        path.write_text(path.read_text().replace('A usable garden.', 'A garden with an outside change.'))
        self.commit(self.root, 'An outside plan change')
        path.write_text(path.read_text() + '\nAnother note.\n')
        lead.commit_plan(self.root, 'Record more progress', actor=self.root)
        self.assertIn('canonical plan changed', lead.engage(self.root), 'a change it never saw still reaches it')

    def test_a_project_of_one_is_not_told_its_own_plan_changed(self):
        # Dec 16: a lone lead editing its own roadmap got "canonical plan changed" on up to 15 turns of one window
        lead.tested(self.root, self.initial, 'fixture passed', actor=self.root)
        lead.engage(self.root)
        path = self.root / 'ROADMAP.md'
        path.write_text(path.read_text() + '\nMy own progress note.\n')
        self.assertEqual(lead.engage(self.root), '')
        self.commit(self.root, 'Record own progress')
        self.assertEqual(lead.engage(self.root), '')
        self.assertEqual(lead.info(self.root)['engagements'][str(self.root.resolve())]['looked_revision'],
                         lead.revision(self.root), 'what it has seen still advances')

    def test_unread_outside_plan_change_is_not_hidden_by_a_following_own_edit(self):
        self.pair()
        lead.start_item(self.root, 'R2', actor=self.root)
        lead.engage(self.root)
        path = self.root / 'ROADMAP.md'
        path.write_text(path.read_text().replace('A usable garden.', 'A garden with an outside change.'))
        before = lead.revision(self.root)
        path.write_text(path.read_text() + '\nMy own progress note.\n')
        expected = lead.revision(self.root)
        commit = lead.commit_plan(self.root, 'Record own progress', source=self.root,
                                  before_revision=before, expected_revision=expected)
        lead.tested(self.root, commit, 'fixture passed')
        first, old_token = lead.engage(self.root, mark=False, with_receipt=True)
        self.assertIn('canonical Vision/roadmap changed', first)
        lead.update(self.root, lambda g: g['assignments']['R2'].update(state='integrated'))
        lead.start_item(self.root, 'R3', actor=self.root)
        second, token = lead.engage(self.root, mark=False, with_receipt=True)
        self.assertIn('canonical Vision/roadmap changed', second)
        lead.acknowledge_engagement(self.root, old_token)
        self.assertNotEqual(lead.info(self.root)['engagements'][str(self.root)]['looked_revision'], expected)
        lead.acknowledge_engagement(self.root, token)
        self.assertEqual(lead.engage(self.root), '')

    def test_retired_pending_receipt_cannot_replace_a_new_member_catch_up(self):
        (self.helper / '.board' / 'settings.json').write_text(json.dumps(dict(workdir=str(self.root))))
        self.pair()
        self.helper_job()
        (self.root / 'first.txt').write_text('first outside change')
        first = self.commit(self.root, 'First outside change')
        lead.tested(self.root, first, 'fixture passed')
        _, retired = lead.engage(self.helper, mark=False, with_receipt=True)
        lead.update(self.root, lambda g: g['assignments']['R2'].update(state='integrated'))
        (self.root / 'second.txt').write_text('second outside change')
        latest = self.commit(self.root, 'Second outside change')
        lead.tested(self.root, latest, 'fixture passed')
        text, token = lead.engage(self.helper, mark=False, with_receipt=True)
        self.assertIn('First outside change', text)
        self.assertIn('Second outside change', text)
        lead.acknowledge_engagement(self.helper, retired)
        lead.acknowledge_engagement(self.helper)
        self.assertEqual(lead.info(self.root)['engagements'][str(self.helper)]['looked_at'], self.initial)
        lead.acknowledge_engagement(self.helper, token)
        g = lead.info(self.root)
        self.assertEqual(g['engagements'][str(self.helper)]['looked_at'], latest)
        self.assertEqual(g['assignments']['R2']['pending_look']['token'], retired)
        self.assertEqual(lead.engage(self.helper), '')
        self.helper_job('R3')
        self.assertEqual(lead.engage(self.helper), '')

    def test_git_catch_up_filters_own_sources_without_truncating_others(self):
        self.pair()
        before = self.initial
        lead.git(self.root, 'commit', '--allow-empty', '-m', 'My own checkpoint',
                 '--trailer', 'Colony-Agent: ' + self.helper.name)
        for number in range(14):
            lead.git(self.root, 'commit', '--allow-empty', '-m', f'Outside completed work {number}')
        target = lead.git(self.root, 'rev-parse', 'HEAD')
        subjects = lead.catch_up_subjects(self.root, before, target, self.helper)
        self.assertEqual(len(subjects), 14)
        self.assertNotIn('My own checkpoint', subjects)
        self.assertIn('Outside completed work 0', subjects)
        self.assertIn('Outside completed work 13', subjects)
        (self.helper / '.board' / 'settings.json').write_text(json.dumps(dict(workdir=str(self.root))))
        g = lead.switch(self.root, self.helper)
        lead.finish_handoff(self.root, g['generation'])
        lead.tested(self.helper, target, 'passed', actor=self.helper)
        note = lead.engage(self.helper)
        self.assertNotIn('My own checkpoint', note)
        self.assertIn('Outside completed work 0', note)
        self.assertIn('Outside completed work 13', note)

    def test_real_conflict_routes_hashes_to_recent_file_developer_and_aborts(self):
        self.pair(); job = self.helper_job(); work = Path(job['workspace'])
        (work / 'file.txt').write_text('helper change\n')
        (self.root / 'file.txt').write_text('lead change\n')
        target = self.commit(self.root, 'Lead R3 file change')
        lead.tested(self.root, target, 'fixture passed')
        lead.update(self.root, lambda g: g.update(integrations=[dict(item='R3', owner=str(self.root), files=['file.txt'], commit=target)]))
        with self.assertRaisesRegex(ValueError, 'Sync conflict'):
            lead.sync_item(self.helper, 'R2', actor=self.helper)
        value = lead.info(self.root)['assignments']['R2']; evidence = value['conflict']; entry = evidence['files'][0]
        self.assertEqual(entry['path'], 'file.txt')
        self.assertEqual(entry['recipient'], str(self.root))
        self.assertEqual(entry['item'], 'R3')
        self.assertTrue(entry['both_changed'])
        self.assertEqual(len({entry['base'], entry['ours'], entry['theirs']}), 3)
        self.assertEqual(lead.git(work, 'rev-parse', 'HEAD'), evidence['checkpoint'])
        self.assertFalse(lead.git(work, 'ls-files', '-u'))
        self.assertEqual((work / 'file.txt').read_text(), 'helper change\n')
        notices = len(board.notes(self.root))
        with self.assertRaises(ValueError):
            lead.sync_item(self.helper, 'R2', actor=self.helper)
        self.assertEqual(len(board.notes(self.root)), notices, 'repeated hooks do not repeat conflict mail')
        # The routed developer deliberately resolves the preserved versions.
        (work / 'file.txt').write_text('lead change\n')
        self.commit(work, 'Resolve R2 against tested target')
        lead.sync_item(self.helper, 'R2', actor=self.helper)
        self.assertNotIn('sync_error', lead.info(self.root)['assignments']['R2'])

    def test_unassigned_existing_helper_syncs_only_when_engaged(self):
        branch = self.base / 'helper-work'
        lead.git(self.root, 'worktree', 'add', '-b', 'helper-existing', str(branch))
        (self.helper / '.board' / 'settings.json').write_text(json.dumps(dict(workdir=str(branch))))
        self.pair()
        (self.root / 'completed.txt').write_text('completed')
        target = self.commit(self.root, 'Completed garden feature')
        lead.tested(self.root, target, 'passed')
        self.assertFalse((branch / 'completed.txt').exists(), 'dormant helper is untouched')
        (branch / 'unfinished.txt').write_text('preserve')
        note = lead.engage(self.helper, mark=False)
        self.assertIn('Completed garden feature', note)
        self.assertIn('No item is assigned', note)
        self.assertTrue((branch / 'completed.txt').exists())
        self.assertTrue((branch / 'unfinished.txt').exists())
        self.assertEqual(lead.info(self.root)['assignments'], {})
        second, token = lead.engage(self.helper, mark=False, with_receipt=True)
        self.assertIn('Completed garden feature', second)
        lead.acknowledge_engagement(self.helper, token)
        self.assertEqual(lead.engage(self.helper), '')

    def test_primary_catches_up_in_its_branch_and_preserves_dirty_work(self):
        self.pair()
        work = self.base / 'primary-work'
        lead.git(self.root, 'worktree', 'add', '-b', 'primary-existing', str(work))
        (self.root / '.board' / 'settings.json').write_text(json.dumps(dict(workdir=str(work))))
        (work / 'file.txt').write_text('unfinished primary work\n')
        (work / 'draft.txt').write_text('new unfinished work')
        (work / 'AGENTS.md').write_text('generated instructions')
        (self.root / 'helper-feature.txt').write_text('completed helper work')
        target = self.commit(self.root, 'Helper completed reminders')
        lead.tested(self.root, target, 'passed')
        (self.root / 'untested.txt').write_text('unfinished integration work')
        self.commit(self.root, 'Still untested')
        note = lead.engage(self.root, mark=False)
        self.assertIn('Helper completed reminders', note)
        self.assertNotIn('Still untested', note)
        self.assertNotIn('without a project goal', note)
        self.assertTrue((work / 'helper-feature.txt').exists())
        self.assertFalse((work / 'untested.txt').exists())
        self.assertEqual((work / 'file.txt').read_text(), 'unfinished primary work\n')
        self.assertTrue((work / 'draft.txt').exists())
        self.assertNotIn('AGENTS.md', lead.git(work, 'ls-files'))
        second, token = lead.engage(self.root, mark=False, with_receipt=True)
        self.assertIn('Helper completed reminders', second)
        lead.acknowledge_engagement(self.root, token)
        self.assertEqual(lead.engage(self.root), '')

    def test_engagement_sets_generated_instructions_aside_around_its_merge(self):
        # colony-codex's dev report: a member's tracked AGENTS.md, rewired in place by colony, refused its catch-up merge
        self.pair()
        (self.root / 'AGENTS.md').write_text('instructions v1\n')
        lead.tested(self.root, self.commit(self.root, 'Tracked instructions'), 'passed')
        branch = self.base / 'helper-work'
        lead.git(self.root, 'worktree', 'add', '-b', 'helper-existing', str(branch))
        (self.helper / '.board' / 'settings.json').write_text(json.dumps(dict(workdir=str(branch))))
        wired = 'instructions v1\nwired locally by colony\n'
        (branch / 'AGENTS.md').write_text(wired)
        # the merge leaves the tracked instructions as they were: the local text comes back as it was
        (self.root / 'completed.txt').write_text('completed')
        lead.tested(self.root, self.commit(self.root, 'Completed garden feature'), 'passed')
        self.assertIn('Completed garden feature', lead.engage(self.helper, mark=False))
        self.assertTrue((branch / 'completed.txt').exists())
        self.assertEqual((branch / 'AGENTS.md').read_text(), wired)
        # the merge changes them: the project is wired again on the new text, and the local text is kept aside
        (self.root / 'AGENTS.md').write_text('instructions v2\n')
        lead.tested(self.root, self.commit(self.root, 'New guidance'), 'passed')
        with patch.object(board, 'wire') as wire:
            note = lead.engage(self.helper, mark=False)
        self.assertIn('New guidance', note)
        self.assertNotIn('could not finish', note)
        [(called, ), _] = wire.call_args
        self.assertEqual(Path(called), self.helper)
        self.assertEqual((branch / 'AGENTS.md').read_text(), 'instructions v2\n')
        kept = (board.home() / 'instructions-before-sync').glob('*-AGENTS.md')
        self.assertIn(wired, [k.read_text() for k in kept])

    def test_outgoing_lead_receives_changes_already_landed_on_canonical_main(self):
        self.pair()
        g = lead.switch(self.root, self.helper)
        lead.finish_handoff(self.root, g['generation'])
        (self.root / 'new.txt').write_text('incoming lead completed work')
        target = self.commit(self.root, 'Incoming lead completed feature')
        lead.tested(self.helper, target, 'passed', actor=self.helper)
        note = lead.engage(self.root)
        self.assertIn('Incoming lead completed feature', note)
        self.assertEqual(lead.engage(self.root), '')

    def test_assignment_keeps_unread_catch_up_and_acknowledges_member_cursor(self):
        self.pair()
        (self.helper / '.board' / 'settings.json').write_text(json.dumps(dict(workdir=str(self.root))))
        (self.root / 'completed.txt').write_text('completed before assignment')
        path = self.root / 'ROADMAP.md'
        path.write_text(path.read_text().replace('[ ] R2', '[x] R2'))
        target = self.commit(self.root, 'Completed water log before engagement')
        lead.tested(self.root, target, 'passed')
        self.assertIn('Completed water log before engagement', lead.engage(self.helper, mark=False))
        (self.root / 'another.txt').write_text('another completed change')
        target = self.commit(self.root, 'Another completed change before assignment')
        lead.tested(self.root, target, 'passed')
        job = self.helper_job('R3')
        self.assertEqual(job['base'], target)
        self.assertEqual(job['looked_at'], self.initial)
        second, token = lead.engage(self.helper, mark=False, with_receipt=True)
        self.assertIn('Completed water log before engagement', second)
        self.assertEqual(lead.info(self.root)['engagements'][str(self.helper)]['looked_at'], self.initial)
        lead.acknowledge_engagement(self.helper, token)
        self.assertEqual(lead.info(self.root)['engagements'][str(self.helper)]['looked_at'], target)
        lead.pair(self.root, self.helper)
        self.assertEqual(lead.info(self.root)['engagements'][str(self.helper)]['looked_at'], target)
        self.assertEqual(lead.engage(self.helper), '')

    def test_checkpoint_excludes_already_staged_generated_files(self):
        self.pair(); job = self.helper_job(); work = Path(job['workspace'])
        (work / 'real.txt').write_text('work to preserve')
        for name in ('AGENTS.md', 'CLAUDE.md', '.board/cache', '.claude/settings.json', '.codex/config.toml'):
            path = work / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('generated state')
            lead.git(work, 'add', '-f', '--', name)
        lead.checkpoint(work, 'Checkpoint only work', self.helper)
        names = lead.git(work, 'diff-tree', '--no-commit-id', '--name-only', '-r', 'HEAD').splitlines()
        self.assertEqual(names, ['real.txt'])
        staged = lead.git(work, 'diff', '--cached', '--name-only').splitlines()
        self.assertEqual(set(staged), {'AGENTS.md', 'CLAUDE.md', '.board/cache', '.claude/settings.json', '.codex/config.toml'})

    def test_unassigned_engagement_keeps_an_existing_merge_untouched(self):
        self.pair()
        work = self.base / 'existing-merge'
        lead.git(self.root, 'worktree', 'add', '-b', 'existing-merge', str(work))
        (self.helper / '.board' / 'settings.json').write_text(json.dumps(dict(workdir=str(work))))
        (work / 'file.txt').write_text('my change\n')
        self.commit(work, 'My change')
        (self.root / 'file.txt').write_text('other change\n')
        target = self.commit(self.root, 'Other change')
        lead.tested(self.root, target, 'passed')
        lead.git(work, 'merge', '--no-edit', target, check=False)
        stages = lead.git(work, 'ls-files', '-u')
        self.assertTrue(stages)
        self.assertIn('merge already in progress', lead.engage(self.helper))
        self.assertEqual(lead.git(work, 'ls-files', '-u'), stages)

    def test_a_helper_console_acts_as_itself_in_an_unrelated_worktree_and_leaves_it_alone(self):
        # a console's commands are its own project's wherever it stands: taken by the folder, they acted as another
        # project or grew a .board in a folder that is no project's (agentpost's silent misattribution)
        self.pair(); work = self.base / 'unrelated'
        lead.git(self.root, 'worktree', 'add', '-b', 'unrelated', str(work))
        with patch.dict(os.environ, COLONY_PROJECT=str(self.helper)):
            self.assertEqual(board.root_of(work), self.helper)
        self.assertFalse((work / '.board').exists())

    def test_delete_modify_conflict_records_absent_version(self):
        self.pair(); job = self.helper_job(); work = Path(job['workspace'])
        (work / 'file.txt').unlink()
        (self.root / 'file.txt').write_text('modified main file\n')
        target = self.commit(self.root, 'Modify R3 file')
        lead.tested(self.root, target, 'passed')
        with self.assertRaisesRegex(ValueError, 'Sync conflict'):
            lead.sync_item(self.helper, 'R2')
        file = lead.info(self.root)['assignments']['R2']['conflict']['files'][0]
        self.assertIsNone(file['ours'])
        self.assertTrue(file['base'] and file['theirs'] and file['both_changed'])

    def test_a_gate_quietly_reaches_only_the_member_at_work_on_its_item(self):
        self.pair()
        lead.pair(self.root, self.other, actor=self.root)
        self.helper_job('R2')
        members = (self.root, self.helper, self.other)
        before = {m: len(board.notes(m)) for m in members}
        def gate(root, *args):
            with patch.object(board, 'root_of', return_value=root), patch.object(continuation, 'tick'), redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(['gate', *args]), 0)
        gate(self.root, 'Keep the log format?', '--item', 'R2', '--why', 'R2 stores it')
        gate(self.root, 'Email or SMS?', '--item', 'R3', '--why', 'Nobody works on R3 yet')
        gate(self.root, 'Rename the project?', '--why', 'No item')
        gate(self.helper, 'Index the log?', '--item', 'R2', '--why', 'Its own item')
        [note] = board.notes(self.helper)[before[self.helper]:]
        self.assertEqual((note['author'], note.get('quiet')), ('colony', True))
        self.assertIn('Keep the log format?', note['text'])
        self.assertEqual([len(board.notes(m)) for m in (self.root, self.other)], [before[self.root], before[self.other]])

    def test_instructions_hold_no_lead_state_and_the_checkpoint_guidance_once(self):
        self.pair()
        for key, member in (('claude', self.root), ('codex', self.helper)):
            folder = self.base / ('wired-' + key)
            folder.mkdir()
            program = providers.get(key)
            program.wire(folder, board.protocol(member))
            text = (folder / program.instructions).read_text()
            self.assertTrue(lead.role_text(member))
            self.assertNotIn(lead.role_text(member), text, 'who leads reaches the agent fresh at each session start')
            self.assertNotIn('Ownership generation', text)
            self.assertEqual(text.count('A pause point agreed with the person'), 1)
            self.assertEqual('(/goal)' in text, key == 'codex', 'only Codex has a native goal')
        self.assertNotIn('A pause point agreed with the person', board.BEGIN + board.JOIN)
        with (patch.object(board, 'root_of', return_value=self.root), patch.object(cli, '_hook_input', return_value={}),
              patch.object(providers, 'discover'), redirect_stdout(io.StringIO()) as out):
            self.assertEqual(cli.main(['notes', '--deliver', '--session']), 0)
        self.assertIn(lead.role_text(self.root), out.getvalue())
        self.assertNotIn('A pause point agreed with the person', out.getvalue(), 'the instruction file already holds it')

    def test_single_agent_checkpoint_does_not_set_up_integration_locks(self):
        c = progress.define(self.root, 'M1', 'Usable garden', 'Works', items=['R2'])
        progress.start(self.root, c['id'])
        self.assertNotIn('helper', progress.objective(self.root, self.root).lower())
        self.assertNotIn('helper', lead.role_text(self.root).lower())
        with lead.operation_lock(self.root, 'integration'):
            self.assertFalse((board.home() / 'locks').exists())

    def test_failed_delivery_never_pushes(self):
        self.pair(); job = self.helper_job(); work = Path(job['workspace'])
        (work / 'feature.txt').write_text('ready')
        self.commit(work, 'Complete R2')
        lead.handback(self.helper, 'R2')
        real_git, pushed = lead.git, []
        def git(root, *args, **kwargs):
            if args and args[0] == 'push':
                pushed.append(args)
            return real_git(root, *args, **kwargs)
        with patch.object(lead, 'git', side_effect=git):
            with self.assertRaisesRegex(ValueError, 'Delivery failed'):
                lead.integrate(self.helper, 'R2', 'true', actor=self.helper, deploy='false', push=True)
        self.assertFalse(pushed)
        self.assertEqual(lead.info(self.root)['assignments']['R2']['state'], 'deploying')

    def test_failed_checks_do_not_advance_target_and_completer_can_retry(self):
        self.pair(); job = self.helper_job(); work = Path(job['workspace'])
        (work / 'feature.txt').write_text('ready')
        self.commit(work, 'Complete R2')
        lead.handback(self.helper, 'R2', actor=self.helper)
        with self.assertRaisesRegex(ValueError, 'completing'):
            lead.integrate(self.root, 'R2', 'true', actor=self.root)
        with self.assertRaisesRegex(ValueError, 'checks failed') as silent:
            lead.integrate(self.helper, 'R2', 'false', actor=self.helper)
        # a check that failed without a word is said as that, with its exit status; the warning about changed
        # files is kept for a check that did change them (a project's report: a silent exit 1 on a clean tree read
        # as changed files, and sent its agent looking through the checkout)
        self.assertIn('exited 1', str(silent.exception)); self.assertNotIn('tracked files', str(silent.exception))
        with self.assertRaisesRegex(ValueError, 'changed tracked files'):
            lead.integrate(self.helper, 'R2', "sh -c 'echo more >> feature.txt'", actor=self.helper)
        self.assertEqual(lead.info(self.root)['integrated'], self.initial)
        self.assertEqual(lead.info(self.root)['assignments']['R2']['state'], 'testing')
        value = lead.integrate(self.helper, 'R2', 'true', actor=self.helper)
        self.assertEqual(value['state'], 'integrated')
        self.assertEqual(lead.info(self.root)['integrated'], lead.git(self.root, 'rev-parse', 'HEAD'))
        self.assertEqual((self.root / 'feature.txt').read_text(), 'ready')
        with patch.dict(os.environ, COLONY_PROJECT=str(self.helper)):
            self.assertEqual(board.root_of(work), self.helper, 'Stop hook keeps its identity after delivery')
        reopened = lead.start_item(self.helper, 'R2', actor=self.helper)
        self.assertEqual(reopened['workspace'], str(work), 'corrections reuse only their own item workspace')
        self.assertEqual(reopened['base'], lead.info(self.root)['integrated'])

    def test_r74_lands_exactly_the_tested_commit_never_a_later_lead_commit(self):
        self.pair()
        work = Path(self.helper_job()['workspace'])
        (work / 'feature.txt').write_text('ready'); self.commit(work, 'Complete R2')
        lead.handback(self.helper, 'R2', actor=self.helper)
        real_run = subprocess.run
        def run(args, **kwargs):
            if args == ['fixture-check']:
                self.assertNotEqual(Path(kwargs['cwd']).resolve(), self.root.resolve(), 'checks never run in the lead checkout')
                (self.root / 'lead.txt').write_text('mid-test'); self.commit(self.root, 'Lead commit during the checks')
                return subprocess.CompletedProcess(args, 0, '', '')
            return real_run(args, **kwargs)
        with patch.object(subprocess, 'run', side_effect=run):
            with self.assertRaisesRegex(ValueError, 'moved while the checks ran'):
                lead.integrate(self.helper, 'R2', 'fixture-check', actor=self.helper)
        self.assertEqual(lead.info(self.root)['integrated'], self.initial, 'an untested lead commit is never recorded')
        self.assertFalse((self.root / 'feature.txt').exists())
        value = lead.integrate(self.helper, 'R2', 'true', actor=self.helper)
        self.assertEqual(value['state'], 'integrated')
        self.assertEqual(lead.info(self.root)['integrated'], value['testing_commit'])
        self.assertEqual(lead.git(self.root, 'rev-parse', 'HEAD'), value['testing_commit'])
        self.assertTrue((self.root / 'lead.txt').exists() and (self.root / 'feature.txt').exists())
        self.assertFalse(work.exists(), 'the finished item worktree is removed')
        self.assertNotIn(value['branch'], lead.git(self.root, 'branch', '--list'))

    def test_r74_failed_checks_leave_the_lead_branch_untouched(self):
        self.pair()
        work = Path(self.helper_job()['workspace'])
        (work / 'feature.txt').write_text('ready'); self.commit(work, 'Complete R2')
        lead.handback(self.helper, 'R2', actor=self.helper)
        with self.assertRaisesRegex(ValueError, 'checks failed'):
            lead.integrate(self.helper, 'R2', 'false', actor=self.helper)
        self.assertEqual(lead.git(self.root, 'rev-parse', 'HEAD'), self.initial)
        (self.root / 'lead.txt').write_text('later'); self.commit(self.root, 'Later lead work')
        self.assertEqual(lead.integrate(self.helper, 'R2', 'true', actor=self.helper)['state'], 'integrated')

    def test_r74_dirty_lead_checkout_neither_blocks_nor_is_committed(self):
        self.pair()
        work = Path(self.helper_job()['workspace'])
        (work / 'feature.txt').write_text('ready'); self.commit(work, 'Complete R2')
        lead.handback(self.helper, 'R2', actor=self.helper)
        plan = self.root / 'ROADMAP.md'
        plan.write_text(plan.read_text().replace('[ ] R4', '[~] R4'))
        (self.root / 'scratch.txt').write_text('half done')
        lead.integrate(self.helper, 'R2', 'true', actor=self.helper)
        self.assertIn('[~] R4', plan.read_text(), "the lead's unfinished edit is kept, uncommitted")
        self.assertIn('ROADMAP.md', lead.git(self.root, 'status', '--porcelain'))
        self.assertIn('scratch.txt', lead.git(self.root, 'status', '--porcelain'))

    def test_r74_lead_item_sync_never_checkpoints_the_lead_checkout(self):
        self.pair()
        lead.start_item(self.root, 'R4', actor=self.root)
        work = Path(self.helper_job()['workspace'])
        (work / 'feature.txt').write_text('ready'); self.commit(work, 'Complete R2')
        lead.handback(self.helper, 'R2', actor=self.helper)
        lead.integrate(self.helper, 'R2', 'true', actor=self.helper)
        head = lead.git(self.root, 'rev-parse', 'HEAD')
        (self.root / 'file.txt').write_text('half done\n')
        (self.root / 'scratch.txt').write_text('scratch')
        lead.engage(self.root)
        self.assertEqual(lead.git(self.root, 'rev-parse', 'HEAD'), head, 'no checkpoint commit of unfinished lead work')
        self.assertEqual((self.root / 'file.txt').read_text(), 'half done\n')

    def test_r74_a_rejecting_commit_hook_never_breaks_engagement(self):
        self.pair()
        work = Path(self.helper_job()['workspace'])
        hooks = Path(lead.git(self.root, 'rev-parse', '--git-common-dir'))
        hooks = (hooks if hooks.is_absolute() else self.root / hooks) / 'hooks'
        hooks.mkdir(exist_ok=True)
        (hooks / 'pre-commit').write_text('#!/bin/sh\nexit 1\n'); (hooks / 'pre-commit').chmod(0o755)
        (self.root / 'lead.txt').write_text('x'); lead.git(self.root, 'add', '--all')
        lead.git(self.root, 'commit', '-qm', 'Lead work', '--no-verify')
        lead.tested(self.root, lead.git(self.root, 'rev-parse', 'HEAD'), 'fixture passed')
        (work / 'draft.txt').write_text('unfinished')
        lead.engage(self.helper)
        self.assertTrue((work / 'lead.txt').exists(), 'synced despite the hook')
        self.assertIn('Checkpoint', lead.git(work, 'log', '-2', '--format=%s'))

    def test_r74_unlinked_items_run_in_parallel_and_only_explicit_links_wait(self):
        plan = self.root / 'ROADMAP.md'
        plan.write_text(PLAN.replace('- [ ] R4 Sharing', '- [ ] R4 Sharing\n- [ ] R5 Export (after R4)'))
        self.commit(self.root, 'Add R5'); self.initial = lead.git(self.root, 'rev-parse', 'HEAD')
        self.pair(); lead.pair(self.root, self.other)
        self.helper_job('R2')
        self.helper_job('R4', self.other)                     # R4 follows R3 on the page but declares no link
        lead.assign(self.root, 'R5', self.root, actor=self.root)
        with self.assertRaisesRegex(ValueError, 'R4'):
            lead.start_item(self.root, 'R5', actor=self.root)

    def test_r74_a_plain_later_heading_is_its_own_section(self):
        (self.root / 'ROADMAP.md').write_text(PLAN + '\n## Notes\nprose\n\n## Later\n- [ ] R10 Someday\n')
        road = board.roadmap(self.root)
        self.assertEqual([m['id'] for m in road['milestones']], ['M1', 'M2', 'M9', 'Later'])
        self.assertEqual([i['id'] for i in road['milestones'][2]['items']], ['R9'])
        with self.assertRaises(ValueError):
            progress.define(self.root, 'Later', 'Someday', 'Done')

    def test_r74_a_failed_sync_never_loses_the_turns_mail(self):
        from colony import mail
        self.pair()
        board.append(self.root, mail.FILE, dict(type='message', id='m1', at=board.now(), to=mail.address(self.root),
                     text='Please look at the water log.', ask=False, re=None, urgent=False, **{'from': 'garden-codex'}))
        out = io.StringIO()
        here = os.getcwd(); os.chdir(self.root); self.addCleanup(os.chdir, here)
        self.assertEqual(board.root_of(), self.root.resolve(), 'the hook runs against the fixture, not this repository')
        with patch.object(lead, 'engage', side_effect=RuntimeError('hook rejected')), \
                patch.dict(os.environ, COLONY_PROJECT=str(self.root)), patch('sys.stdin', io.StringIO('{}')), redirect_stdout(out):
            cli.main(['notes', '--deliver'])
        self.assertIn('could not sync', out.getvalue())
        self.assertIn('water log', out.getvalue())
        self.assertFalse([m for m in mail.inbox(self.root) if not m['delivered_at']], 'marked only once shown')

    def test_r74_delivery_never_runs_from_a_checkout_that_differs_from_the_tested_commit(self):
        self.pair()
        work = Path(self.helper_job()['workspace'])
        (work / 'feature.txt').write_text('ready'); self.commit(work, 'Complete R2')
        lead.handback(self.helper, 'R2', actor=self.helper)
        (self.root / 'file.txt').write_text('UNFINISHED LEAD CHANGE\n')
        with self.assertRaisesRegex(ValueError, 'Delivery waits'):
            lead.integrate(self.helper, 'R2', 'true', actor=self.helper, deploy='true')
        self.assertEqual(lead.info(self.root)['assignments']['R2']['state'], 'deploying')
        self.assertFalse(lead.info(self.root)['assignments']['R2'].get('deployed'))
        (self.root / 'file.txt').write_text('original\n')
        self.assertTrue(lead.integrate(self.helper, 'R2', 'true', actor=self.helper, deploy='true')['deployed'])

    def test_r74_a_failed_plan_commit_keeps_the_review_open_for_the_same_approval(self):
        c = self.completed_candidate()
        with patch.object(lead, 'commit_plan', side_effect=ValueError('hook rejected')):
            with self.assertRaisesRegex(ValueError, 'hook rejected'):
                progress.decide(self.root, c['candidate']['id'], 'approve')
        self.assertEqual(progress.current(self.root)['state'], 'review')
        self.assertIn('[?] R2', (self.root / 'ROADMAP.md').read_text())
        progress.decide(self.root, c['candidate']['id'], 'approve')
        self.assertIn('[x] R2', (self.root / 'ROADMAP.md').read_text())

    def test_own_unstamped_commits_are_stamped_by_the_hook_and_left_out_of_my_catch_up(self):
        self.pair()
        work = Path(self.helper_job()['workspace'])
        (work / 'feature.txt').write_text('ready'); self.commit(work, 'Helper builds R2')
        lead.handback(self.helper, 'R2', actor=self.helper)
        lead.engage(self.root)
        here = os.getcwd(); os.chdir(self.root); self.addCleanup(os.chdir, here)
        (self.root / 'lead.txt').write_text('x'); self.commit(self.root, 'Lead plain commit', hooks=True)
        self.assertIn('Colony-Agent: garden', lead.git(self.root, 'log', '-1', '--format=%B'))
        lead.integrate(self.helper, 'R2', 'true', actor=self.helper)
        text = lead.engage(self.root)
        self.assertIn('Helper builds R2', text)
        self.assertNotIn('Lead plain commit', text)
        self.assertNotIn('Merge', text)

    def test_parallel_finishers_wait_sync_and_test_in_order(self):
        self.pair(); lead.pair(self.root, self.other)
        for iid, who in (('R2', self.helper), ('R3', self.other)):
            job = self.helper_job(iid, who); work = Path(job['workspace'])
            (work / (iid + '.txt')).write_text(iid)
            self.commit(work, 'Complete ' + iid)
            lead.handback(who, iid, actor=who)
        entered, release = threading.Event(), threading.Event()
        real_run, calls, results = subprocess.run, [], []
        def run(args, **kwargs):
            if args == ['fixture-check']:
                calls.append(lead.git(kwargs['cwd'], 'rev-parse', 'HEAD'))     # the commit actually tested
                if len(calls) == 1:
                    entered.set(); release.wait(3)
                return subprocess.CompletedProcess(args, 0, '', '')
            return real_run(args, **kwargs)
        def finish(who, iid):
            try: results.append(lead.integrate(who, iid, 'fixture-check', actor=who))
            except Exception as e: results.append(e)
        with patch.object(subprocess, 'run', side_effect=run):
            one = threading.Thread(target=finish, args=(self.helper, 'R2')); one.start()
            self.assertTrue(entered.wait(3))
            two = threading.Thread(target=finish, args=(self.other, 'R3')); two.start()
            self.assertEqual(len(calls), 1)
            release.set(); one.join(4); two.join(4)
        self.assertEqual(len(results), 2)
        self.assertTrue(all(isinstance(v, dict) for v in results), results)
        self.assertEqual(len(calls), 2)
        self.assertTrue((self.root / 'R2.txt').exists() and (self.root / 'R3.txt').exists())
        self.assertEqual(lead.info(self.root)['assignments']['R3']['base'], calls[0])

    def test_checkpoint_bundles_review_and_dismissal_never_approves(self):
        self.pair()
        c = progress.define(self.root, 'M1', 'Useful garden', 'Both functions work', 'Open the document')
        progress.start(self.root, c['id'])
        path = self.root / 'ROADMAP.md'
        path.write_text(PLAN.replace('- [ ] R2', '- [?] R2').replace('- [ ] R3', '- [?] R3'))
        self.commit(self.root, 'Built version')
        commit = lead.git(self.root, 'rev-parse', 'HEAD'); lead.tested(self.root, commit, 'all passed')
        artifact = self.root / 'deliverable.txt'; artifact.write_text('A coherent document')
        idle = dict(state='idle', lines=[])
        with patch.object(board.console, 'snapshot', return_value=idle):
            self.assertEqual(board.waiting_items(self.root), [])
            c = progress.ready(self.root, str(artifact), commit, 'all passed', ask='Does it work as you expect?')
            [waiting] = board.waiting_items(self.root)
            self.assertEqual(waiting['kind'], 'checkpoint')
            self.assertEqual(board.waiting_items(self.helper), [])
            board.clear_waiting(self.root, waiting['key'])
            self.assertEqual(progress.current(self.root)['state'], 'review')
            self.assertIn('human review', progress.hold(self.root, self.root))
            self.assertEqual(board.waiting_items(self.root), [])
        with self.assertRaisesRegex(ValueError, 'no longer current'):
            progress.decide(self.root, 'stale-candidate', 'approve')
        artifact.write_text('Changed after review')
        with self.assertRaisesRegex(ValueError, 'changed or moved since'):
            progress.decide(self.root, c['candidate']['id'], 'approve')
        c = progress.ready(self.root, str(artifact), commit, 'all passed', ask='Does it work as you expect?')
        progress.decide(self.root, c['candidate']['id'], 'approve')
        self.assertIsNone(progress.current(self.root))
        self.assertEqual(board.items(board.roadmap(self.root))['R2']['state'], 'done')
        self.assertEqual(lead.info(self.root)['checkpoints'][0]['state'], 'accepted')

    def test_a_version_its_own_checks_settled_carries_on_and_one_sent_back_stays_the_persons(self):
        # (R198) Nov 26: a working feature, its every check passed, held its project idle for the person's OK
        self.pair()
        c = progress.define(self.root, 'M1', 'Water log works', 'R2 works', items=['R2'])
        progress.start(self.root, c['id'], source=self.root)
        path = self.root / 'ROADMAP.md'
        path.write_text(path.read_text().replace('[ ] R2', '[x] R2'))
        commit = self.commit(self.root, 'Built water log')
        lead.tested(self.root, commit, 'fixture passed')
        artifact = self.base / 'deliverable.txt'
        artifact.write_text('A completed water log')
        with patch.object(board.console, 'snapshot', return_value=dict(state='idle', lines=[])):
            c = progress.ready(self.root, str(artifact), commit, 'fixture passed')
            self.assertEqual((c['state'], c['settled']), ('accepted', 'own checks'))
            self.assertIsNone(progress.current(self.root))
            self.assertEqual(board.waiting_items(self.root), [], "nothing on the person's list")
            self.assertEqual(progress.hold(self.root, self.root), 'no bounded version selected', 'the lead plans the next')
            self.assertIn('nothing waits on the person', progress.SETTLED)
        # an item at [?] is the person's; sent back, and its item then settled by checks, it is theirs to see again
        c = progress.define(self.root, 'M1', 'Reminders work', 'R3 works', items=['R3'])
        progress.start(self.root, c['id'], source=self.root)
        path.write_text(path.read_text().replace('[ ] R3', '[?] R3'))
        commit = self.commit(self.root, 'Built reminders')
        lead.tested(self.root, commit, 'fixture passed')
        c = progress.ready(self.root, str(artifact), commit, 'fixture passed', ask='Do they come on time?')
        self.assertEqual(c['state'], 'review')
        progress.decide(self.root, c['candidate']['id'], 'changes', text='They come too late.')
        progress.start(self.root, c['id'], source=self.root)
        path.write_text(path.read_text().replace('[?] R3', '[x] R3'))
        commit = self.commit(self.root, 'Reminders on time')
        lead.tested(self.root, commit, 'fixture passed')
        c = progress.ready(self.root, str(artifact), commit, 'fixture passed', ask='Do they come on time now?')
        self.assertEqual(c['state'], 'review')
        self.assertEqual(len(progress.waiting(self.root)), 1)

    def test_an_item_of_a_version_under_way_is_not_said_ready_alone(self):
        # Dec 10: a project told the person two items were out for their try; their list held both as items of its
        # version under way, so they never saw them
        self.pair()
        checkpoint = progress.define(self.root, 'M1', 'Water log works', 'R2 works', items=['R2'])
        progress.start(self.root, checkpoint['id'], source=self.root)
        plan = (self.root / 'ROADMAP.md').read_text()
        with patch.object(board, 'root_of', return_value=self.root), redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()) as err:
            self.assertEqual(cli.main(['ready', 'R2', 'The log is in.', '--ask', 'Does it log?']), 2)
        self.assertIn('belongs to a version under way', err.getvalue())
        self.assertIn('colony progress --ready', err.getvalue())
        self.assertEqual((self.root / 'ROADMAP.md').read_text(), plan, 'its mark stays')
        self.assertNotIn('R2', board.ready_notes(self.root), 'no card that would show nothing')

    def test_a_version_waiting_for_review_lets_the_next_start_and_its_card_stays_as_it_was(self):
        # the person, Nov 27: a version waiting on their review lets the next start meanwhile, its card as it is (a
        # project's lead could not start its next version while one waited; their words in roadmap/R200.words.md)
        c = self.completed_candidate()
        [card] = progress.waiting(self.root)
        self.assertEqual(progress.review_handoff(self.root), "This version is waiting for the person's review.")
        following = progress.define(self.root, 'M2', 'Sharing works', 'R4 works', items=['R4'])
        self.assertIn('already approved to run during review', progress.review_handoff(self.root))
        progress.start(self.root, following['id'], source=self.root)
        self.assertEqual((progress.current(self.root)['id'], progress.under_way(self.root)['id']), (following['id'],) * 2)
        path = self.root / 'ROADMAP.md'
        path.write_text(path.read_text().replace('[ ] R4', '[~] R4'))
        lead.tested(self.root, self.commit(self.root, 'Sharing begun'), 'fixture passed')
        self.assertEqual(progress.waiting(self.root), [card], 'newer work on top: its card stays as it was shown')
        self.assertIn('R2', progress.held_items(self.root))
        with patch.object(board.console, 'snapshot', return_value=dict(state='idle', lines=[])):
            page = board.render(board.registry(), 0)      # (R262) a version is the project's state: its Overview's
            self.assertIn('Water log works', page)
            self.assertIn('waiting on your review', page)
            inbox = board.waiting_html(0, self.root)
            self.assertIn('Approve version', inbox)
            self.assertNotIn('Start: ', inbox, 'no planned version to start from it: one is under way')
        third = progress.define(self.root, 'M1', 'Reminders work', 'R3 works', items=['R3'])
        with self.assertRaisesRegex(ValueError, 'Sharing works is under way'):
            progress.decide(self.root, c['candidate']['id'], 'approve', next_checkpoint=third['id'])
        before = len(board.notes(self.root))
        progress.decide(self.root, c['candidate']['id'], 'approve', text='Yes.')
        self.assertEqual(lead.info(self.root)['checkpoints'][0]['state'], 'accepted')
        self.assertEqual(board.items(board.roadmap(self.root))['R2']['state'], 'done')
        self.assertEqual(progress.current(self.root)['id'], following['id'], 'the version under way goes on')
        self.assertIn(progress.ONWARD, board.notes(self.root)[before]['text'])
        # corrections asked of one set aside wait for the version under way to be presented
        path.write_text(path.read_text().replace('[~] R4', '[?] R4'))
        commit = self.commit(self.root, 'Sharing built')
        lead.tested(self.root, commit, 'fixture passed')
        shared = progress.ready(self.root, c['candidate']['artifact'], commit, 'fixture passed', ask='Can you share a log?')
        progress.start(self.root, third['id'], source=self.root)
        progress.decide(self.root, shared['candidate']['id'], 'changes', text='It shares too much.')
        self.assertIn('start once it is presented', board.notes(self.root)[-1]['text'])
        with self.assertRaisesRegex(ValueError, 'must be presented'):
            progress.start(self.root, shared['id'], source=self.root)
        self.assertEqual(progress.current(self.root)['id'], third['id'])

    def test_a_version_set_aside_is_presented_again_with_its_own_commit(self):
        # its stale notice says --version; the version built since has integrated on top, so the newest commit is not its
        c = self.completed_candidate()
        following = progress.define(self.root, 'M2', 'Sharing works', 'R4 works', items=['R4'])
        progress.start(self.root, following['id'], source=self.root)
        path = self.root / 'ROADMAP.md'
        path.write_text(path.read_text().replace('[ ] R4', '[~] R4'))
        lead.tested(self.root, self.commit(self.root, 'Sharing begun'), 'fixture passed')
        Path(c['candidate']['artifact']).write_text('A completed water log, retitled')
        self.assertEqual(progress.waiting(self.root), [], 'stale: it left the Inbox')
        with self.assertRaisesRegex(ValueError, 'no deployment receipt'):
            progress.ready(self.root, c['candidate']['artifact'], c['candidate']['commit'], 'fixture passed',
                           deployed=True, ask='Does it work as you expect?', version=c['id'])
        again = progress.ready(self.root, c['candidate']['artifact'], c['candidate']['commit'], 'fixture passed',
                               ask='Does it work as you expect?', version=c['id'])
        self.assertEqual((again['state'], progress.current(self.root)['id']), ('review', following['id']))
        self.assertEqual(len(progress.waiting(self.root)), 1)
        with self.assertRaisesRegex(ValueError, 'recorded tested integration'):
            progress.ready(self.root, c['candidate']['artifact'], 'f' * 40, 'fixture passed', ask='Does it?', version=c['id'])

    def test_approving_one_card_settles_only_its_version_when_both_show_the_same_artifact(self):
        self.pair()
        first = progress.define(self.root, 'M1', 'Water log works', 'R2 works', items=['R2'])
        following = progress.define(self.root, 'M2', 'Sharing works', 'R4 works', items=['R4'])
        progress.start(self.root, first['id'], source=self.root)
        path = self.root / 'ROADMAP.md'
        path.write_text(path.read_text().replace('[ ] R2', '[?] R2').replace('[ ] R4', '[?] R4'))
        commit = self.commit(self.root, 'Log and sharing built')
        lead.tested(self.root, commit, 'fixture passed')
        artifact = self.base / 'deliverable.txt'
        artifact.write_text('A shareable water log')
        ask = 'Does it work as you expect?'
        first = progress.ready(self.root, str(artifact), commit, 'fixture passed', ask=ask)
        progress.start(self.root, following['id'], source=self.root)
        second = progress.ready(self.root, str(artifact), commit, 'fixture passed', ask=ask)

        progress.decide(self.root, second['candidate']['id'], 'approve')

        self.assertEqual([c['id'] for c in progress.reviews(self.root)], [first['id']])
        items = board.items(board.roadmap(self.root))
        self.assertEqual((items['R2']['state'], items['R4']['state']), ('verify', 'done'))

    def test_an_approval_tapped_by_mistake_is_taken_back(self):
        # Dec 26, dev report: the person tapped Approve on a version that hadn't opened for them
        c = self.completed_candidate()
        ident = c['candidate']['id']
        progress.decide(self.root, ident, 'approve', text="It didn't open.")
        self.assertIsNone(progress.current(self.root))
        with self.assertRaisesRegex(ValueError, 'no longer current'):
            progress.decide(self.root, ident, 'approve')                     # approved already
        with patch.object(board, 'root_of', return_value=self.root), redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()) as err:
            self.assertFalse(cli.main(['progress', '--changes', ident, '--text', 'Not approved: it never opened.']))
        self.assertIn('takes back their approval', err.getvalue())
        back = progress.current(self.root)
        self.assertEqual((back['id'], back['state'], back['run']), (c['id'], 'corrections', c['run'] + 1))
        with self.assertRaisesRegex(ValueError, 'no longer current'):
            progress.decide(self.root, ident, 'changes')                     # taken back once
        # what its own checks settled was never the person's to take back
        lead.update(self.root, lambda g: g['checkpoints'][0].update(state='accepted', settled='own checks',
                                                                    decided_candidate=ident))
        with self.assertRaisesRegex(ValueError, 'no longer current'):
            progress.decide(self.root, ident, 'changes')

    def test_undo_puts_an_approved_version_back_in_review_as_it_was(self):
        # R376 (meec9f5ad): Undo beside the tap, for ten minutes; R4 was done before, and stays so
        c = self.completed_candidate()
        ident, plan = c['candidate']['id'], (self.root / 'ROADMAP.md').read_text()
        before = len(board.notes(self.root))
        progress.decide(self.root, ident, 'approve')
        self.assertEqual(board.items(board.roadmap(self.root))['R2']['state'], 'done')
        progress.take_back(self.root, ident)
        self.assertEqual(progress.current(self.root), c, 'the same version, in every field')
        self.assertEqual((self.root / 'ROADMAP.md').read_text(), plan)
        self.assertEqual(lead.git(self.root, 'status', '--porcelain', '--', 'ROADMAP.md'), '', 'the plan is committed')
        self.assertIsNone(progress.stale(self.root, progress.current(self.root)))
        self.assertEqual(len(progress.waiting(self.root)), 1)
        self.assertEqual(len(board.notes(self.root)), before + 1, 'nothing more is said')
        self.assertFalse(any('approved' in n['text'] for n in board.deliver(self.root)[0]), 'it never reaches the lead')
        progress.take_back(self.root, ident)                                 # tapped twice
        # approved again, and heard this time
        progress.decide(self.root, ident, 'approve')
        board.deliver(self.root)
        progress.take_back(self.root, ident)
        [told] = board.deliver(self.root)[0]
        self.assertIn('took back their approval', told['text'])
        self.assertIn('at [?] again: R2', told['text'])
        self.assertEqual((told['author'], told['urgent']), ('colony', True))
        # past ten minutes it stands
        progress.decide(self.root, ident, 'approve')
        late = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() + 601))
        with patch.object(board, 'now', return_value=late), self.assertRaisesRegex(ValueError, "can't be taken back"):
            progress.take_back(self.root, ident)
        self.assertIsNone(progress.current(self.root))

    def test_undo_of_an_approval_leaves_the_next_version_going_and_lifts_its_own_pause(self):
        c = self.completed_candidate()
        ident = c['candidate']['id']
        progress.decide(self.root, ident, 'approve', next_checkpoint=progress.PAUSE)
        self.assertTrue(board.paused(self.root))
        progress.take_back(self.root, ident)
        self.assertFalse(board.paused(self.root))
        following = progress.define(self.root, 'M2', 'Sharing works', 'R4 works', items=['R4'])
        progress.decide(self.root, ident, 'approve', next_checkpoint=following['id'])
        board.deliver(self.root)
        progress.take_back(self.root, ident)
        self.assertEqual(progress.current(self.root)['id'], following['id'])
        self.assertEqual([v['id'] for v in progress.reviews(self.root)], [c['id']])
        self.assertIn('The version under way carries on', board.notes(self.root)[-1]['text'])
        progress.decide(self.root, ident, 'approve')
        self.assertEqual(board.items(board.roadmap(self.root))['R2']['state'], 'done')

    def test_undo_whose_plan_cannot_be_committed_leaves_the_approval_standing(self):
        c = self.completed_candidate()
        ident = c['candidate']['id']
        progress.decide(self.root, ident, 'approve')
        after = lead.info(self.root)
        with patch.object(lead, 'commit_plan', side_effect=ValueError('no commit')), self.assertRaises(ValueError):
            progress.take_back(self.root, ident)
        self.assertEqual(lead.info(self.root)['checkpoints'], after['checkpoints'])
        self.assertEqual(board.items(board.roadmap(self.root))['R2']['state'], 'done')
        progress.take_back(self.root, ident)
        self.assertEqual(progress.current(self.root), c)

    def test_changing_the_approval_question_invalidates_the_previous_card(self):
        first = self.completed_candidate()
        evidence = first['candidate']
        revised = progress.ready(self.root, evidence['artifact'], evidence['commit'], evidence['checks'],
                                 ask='Does each date have a total?')

        with self.assertRaisesRegex(ValueError, 'no longer current'):
            progress.decide(self.root, evidence['id'], 'approve')
        progress.decide(self.root, revised['candidate']['id'], 'approve')
        self.assertEqual(board.items(board.roadmap(self.root))['R2']['state'], 'done')

    def test_a_card_shown_before_ids_named_their_version_settles_it_only_where_it_is_the_one_waiting(self):
        c = self.completed_candidate()
        legacy_id = '1234567890abcdef'
        lead.update(self.root, lambda g: g['checkpoints'][0]['candidate'].update(id=legacy_id))
        self.assertIsNone(progress.stale(self.root, progress.current(self.root)), 'a card already shown stays as it is')
        lead.update(self.root, lambda g: g['checkpoints'].append(dict(g['checkpoints'][0], id='M1-other')))
        with self.assertRaisesRegex(ValueError, 'no longer current'):
            progress.decide(self.root, legacy_id, 'approve')     # two versions share its id: it settles neither
        lead.update(self.root, lambda g: g['checkpoints'].pop())
        progress.decide(self.root, legacy_id, 'approve')
        self.assertEqual(board.items(board.roadmap(self.root))['R2']['state'], 'done')

    def test_a_version_that_waits_on_the_person_ends_in_the_question_their_approve_answers(self):
        # (R199) the person, Nov 26: a card saying only that it needs them leaves unclear what they decide, and why it
        # was or wasn't approved
        self.pair()
        c = progress.define(self.root, 'M1', 'Reminders work', 'R3 works', items=['R3'])
        progress.start(self.root, c['id'], source=self.root)
        path = self.root / 'ROADMAP.md'
        path.write_text(path.read_text().replace('[ ] R3', '[?] R3'))
        commit = self.commit(self.root, 'Built reminders')
        lead.tested(self.root, commit, 'fixture passed')
        artifact = self.base / 'deliverable.txt'
        artifact.write_text('Reminders')
        for ask in ('', 'Look at the reminders.', 'Do they come on time? Are they loud enough?'):
            with self.assertRaisesRegex(ValueError, 'one sentence'):
                progress.ready(self.root, str(artifact), commit, 'fixture passed', ask=ask)
        self.assertEqual(progress.current(self.root)['state'], 'active', 'nothing presented')
        asked = 'Do the reminders come early enough to water before work?'
        c = progress.ready(self.root, str(artifact), commit, 'fixture passed', ask=asked)
        self.assertEqual((c['state'], c['candidate']['ask']), ('review', asked))
        with patch.object(board.console, 'snapshot', return_value=dict(state='idle', lines=[])):
            card = ''.join(board.waiting_on(0, self.root, '/'))
        self.assertIn(asked, card)
        self.assertLess(card.index('Open the completed work'), card.index(asked), 'the brief, then the question')
        self.assertLess(card.index(asked), card.index('Approve version'), 'last, above its answer')
        progress.decide(self.root, c['candidate']['id'], 'approve', text='Yes, an hour ahead.')
        self.assertIn('asked: ' + asked, board.notes(self.root)[-1]['text'], 'the record says what was approved')

    def test_a_version_stays_approvable_while_the_rest_of_the_plan_moves_on(self):
        # Nov 25: every sign-off shown hours before was refused, as its project had gone on planning
        c = self.completed_candidate()
        [shown] = progress.waiting(self.root)
        path = self.root / 'ROADMAP.md'
        path.write_text(path.read_text().replace('- [ ] R3 Reminders', '- [~] R3 Reminders (risk: precision)'))
        (self.root / 'roadmap').mkdir(exist_ok=True)
        (self.root / 'roadmap' / 'R4.md').write_text('# R4\nSharing, planned.\n')
        self.assertIsNone(progress.stale(self.root, progress.current(self.root)))
        # still valid, it is left as it was: the same card, under the same key, not announced again
        self.assertEqual([w['key'] for w in progress.waiting(self.root)], [shown['key']])
        progress.decide(self.root, c['candidate']['id'], 'approve', text='Yes.')
        self.assertEqual(lead.info(self.root)['checkpoints'][0]['state'], 'accepted')
        self.assertEqual(board.items(board.roadmap(self.root))['R2']['state'], 'done')

    def test_a_version_whose_item_reopened_leaves_the_inbox_and_its_lead_is_asked_once_to_present_it_again(self):
        # the person, Nov 25: what something has invalidated is not left in their Inbox
        c = self.completed_candidate()
        path = self.root / 'ROADMAP.md'
        path.write_text(path.read_text().replace('[?] R2', '[~] R2'))
        before = len(board.notes(self.root))
        with patch.object(board.console, 'snapshot', return_value=dict(state='idle', lines=[])):
            self.assertEqual(board.waiting_items(self.root), [])
            self.assertEqual(board.waiting_items(self.root), [])
        self.assertIn('present it again', progress.hold(self.root, self.root))
        with self.assertRaisesRegex(ValueError, 'R2 is no longer finished in the plan.*left your Inbox'):
            progress.decide(self.root, c['candidate']['id'], 'approve')   # from a page opened before it changed
        notes = board.notes(self.root)[before:]
        self.assertEqual(len(notes), 1)
        self.assertIn('Present the version again', notes[0]['text'])
        self.assertEqual(progress.current(self.root)['state'], 'review')
        path.write_text(path.read_text().replace('[~] R2', '[?] R2'))
        c = progress.ready(self.root, c['candidate']['artifact'], c['candidate']['commit'], 'fixture passed', ask='Does it work as you expect?')
        self.assertEqual([w['key'] for w in progress.waiting(self.root)], ['checkpoint:' + c['id'] + ':' + c['candidate']['id']])
        path.write_text(path.read_text().replace('[?] R2', '[~] R2'))
        progress.waiting(self.root)
        self.assertEqual(len(board.notes(self.root)[before:]), 2)        # a new candidate gone stale is told anew
        path.write_text(path.read_text().replace('[~] R2', '[?] R2'))
        progress.decide(self.root, c['candidate']['id'], 'changes', text='The log loses entries.')
        self.assertEqual(lead.info(self.root)['checkpoints'][0]['state'], 'corrections')

    def test_a_version_card_says_what_its_agent_checked_as_done_and_only_what_is_theirs_to_look_at(self):
        # the person, Nov 25: a card that listed the agent's own definition of done read as checks left to them
        self.pair()
        checkpoint = progress.define(self.root, 'M1', 'Water log works', 'Verify each day totals to the litre',
                                     'Open the log and look at a day', items=['R2'])
        progress.start(self.root, checkpoint['id'], source=self.root)
        path = self.root / 'ROADMAP.md'
        path.write_text(path.read_text().replace('[ ] R2', '[?] R2'))
        commit = self.commit(self.root, 'Built water log')
        lead.tested(self.root, commit, 'fixture passed')
        artifact = self.base / 'deliverable.txt'
        artifact.write_text('A completed water log')
        progress.ready(self.root, str(artifact), commit, '12 log tests passed; each day ties to the meter', ask='Does it work as you expect?')
        with patch.object(board.console, 'snapshot', return_value=dict(state='idle', lines=[])):
            [w] = [w for w in board.waiting_items(self.root) if w['kind'] == 'checkpoint']
            card = board.moment_html(0, self.root, [w], '/')
        self.assertIn("data-project-path='" + str(self.root) + "'>", card, "its name, not its tag's code (a version card showed the code, Nov 26)")
        self.assertIn('checked:</span> 12 log tests passed; each day ties to the meter', card)
        self.assertIn('For you to look at:</span> Open the log and look at a day', card)
        self.assertNotIn('Verify each day totals', card, "the agent's own bar, not the person's task")

    def test_a_version_presented_by_a_relative_path_is_found_from_the_board(self):
        c = self.completed_candidate()
        artifact = self.root / 'out' / 'log.txt'
        artifact.parent.mkdir()
        artifact.write_text('A completed water log')
        cwd = os.getcwd()
        try:
            os.chdir(self.root)
            c = progress.ready(self.root, 'out/log.txt', c['candidate']['commit'], 'fixture passed', ask='Does it work as you expect?')
        finally:
            os.chdir(cwd)
        self.assertEqual(c['candidate']['artifact'], str(artifact.resolve()))
        # one presented before this kept its relative name: it resolves against its project, not the board's folder
        lead.update(self.root, lambda g: g['checkpoints'][0]['candidate'].update(artifact='out/log.txt'))
        self.assertIsNone(progress.stale(self.root, progress.current(self.root)))

    def test_later_and_completed_items_cannot_be_released(self):
        with self.assertRaises(ValueError):
            progress.define(self.root, 'M9', 'Experiments', 'Do experiments')
        with self.assertRaises(ValueError):
            progress.define(self.root, 'M1', 'Again', 'Redo', items=['R1'])

    def test_a_version_under_way_is_restated_only_paused_in_the_persons_words_with_its_items(self):
        # a project's report: the person changed what done means for the version under way, and --define refused it,
        # so its goal and their board kept the definition they had replaced
        c = progress.define(self.root, 'M1', 'Water log works', 'Each day totals', 'Open the log', items=['R2'])
        progress.start(self.root, c['id'], source=self.root)
        started = progress.current(self.root)
        again = dict(items=['R2'], words='Done is a week of entries, not a day.')
        with self.assertRaisesRegex(ValueError, r'colony progress --pause'):
            progress.define(self.root, 'M1', 'Water log keeps a week', 'Seven days total', **again)
        progress.pause(self.root, True, by=self.root, why='the person is rethinking it')
        with self.assertRaisesRegex(ValueError, r'--words'):
            progress.define(self.root, 'M1', 'Water log keeps a week', 'Seven days total', items=['R2'])
        restated = progress.define(self.root, 'M1', 'Water log keeps a week', 'Seven days total', 'Open a week',
                                   mode='check-in', **again)
        self.assertEqual((restated['outcome'], restated['definition'], restated['check'], restated['words'],
                          restated['assumed'], restated['mode']),
                         ('Water log keeps a week', 'Seven days total', 'Open a week', again['words'], False, 'check-in'))
        for kept in ('id', 'milestone', 'state', 'run', 'started_at', 'items', 'at', 'scope_revision'):
            self.assertEqual(restated[kept], started[kept], kept)
        [earlier] = restated['restated']
        self.assertEqual((earlier['outcome'], earlier['definition'], earlier['check'], earlier['words']),
                         ('Water log works', 'Each day totals', 'Open the log', ''))
        self.assertTrue(earlier['replaced_at'])
        self.assertEqual(lead.info(self.root)['checkpoints'], [restated], 'restated in place, never a second version')
        progress.pause(self.root, False)
        goal = progress.objective(self.root, self.root)
        self.assertIn('Water log keeps a week. Done means: Seven days total.', goal)
        self.assertNotIn('Each day totals', goal)
        self.assertIsNone(progress.stale(self.root, progress.current(self.root)), 'a restated version is not stale')
        progress.pause(self.root, True, by=self.root, why='the person changed it once more')
        once_more = progress.define(self.root, 'M1', 'Water log keeps a month', 'Thirty days total', **again)
        self.assertEqual(once_more['mode'], 'check-in', 'restated with no mode named, it keeps how it is settled')
        self.assertEqual(len(once_more['restated']), 2)

    def test_a_restated_version_keeps_its_boundary(self):
        c = progress.define(self.root, 'M1', 'Useful garden', 'Both work')
        self.assertEqual(c['items'], ['R2', 'R3'])
        progress.start(self.root, c['id'], source=self.root)
        progress.pause(self.root, True, by=self.root)
        path = self.root / 'ROADMAP.md'
        path.write_text(path.read_text().replace('- [ ] R3 Reminders (after R1)\n', '- [ ] R3 Reminders (after R1)\n- [ ] R5 Compost\n'))
        with self.assertRaisesRegex(ValueError, r'keep its items \(R2, R3\)'):
            progress.define(self.root, 'M1', 'Useful garden', 'Both work daily', words='Daily, not weekly.')
        path.write_text(path.read_text().replace('- [ ] R5 Compost\n', '').replace('[ ] R2', '[x] R2'))
        restated = progress.define(self.root, 'M1', 'Useful garden', 'Both work daily', words='Daily, not weekly.')
        self.assertEqual(restated['items'], ['R2', 'R3'], 'an item finished since is still in it')
        self.assertEqual(restated['definition'], 'Both work daily')

    def test_approved_items_join_the_version_under_way_only_in_the_persons_words(self):
        # a project's report, Dec 9: told to run more items at once, its lead could not, its version's items fixed
        path = self.root / 'ROADMAP.md'
        path.write_text(path.read_text().replace('- [ ] R3 Reminders (after R1)\n',
                                                 '- [ ] R3 Reminders (after R1)\n- [ ] R5 Compost\n- [ ] R6 Shed. On hold: later\n'))
        c = progress.define(self.root, 'M1', 'Water log works', 'Each day totals', items=['R2'])
        progress.start(self.root, c['id'], source=self.root)
        with self.assertRaisesRegex(ValueError, r'--words'):
            progress.define(self.root, 'M1', 'Water log and compost', 'Both work', items=['R2', 'R5'])
        with self.assertRaisesRegex(ValueError, r"R6 can't join"):
            progress.define(self.root, 'M1', 'All of it', 'All work', items=['R2', 'R5', 'R6'], words='More at once.')
        wider = progress.define(self.root, 'M1', 'Water log and compost', 'Both work', items=['R2', 'R5'],
                                words='More at once.')
        self.assertEqual((wider['id'], wider['items'], wider['state'], wider['definition']),
                         (c['id'], ['R2', 'R5'], 'active', 'Both work'))
        self.assertEqual(wider['restated'][0]['items'], ['R2'])
        self.assertEqual(len(lead.info(self.root)['checkpoints']), 1, 'the same version, never a second')
        self.assertIn('Work only on R2, R5.', progress.objective(self.root, self.root))
        # a project's report, Dec 12: --items and --words without --define printed the report and changed nothing
        path.write_text(path.read_text().replace('- [ ] R5 Compost\n', '- [ ] R5 Compost\n- [ ] R8 Rain barrel\n'))
        with (patch.object(board, 'root_of', return_value=self.root), patch.object(continuation, 'tick'),
              redirect_stdout(io.StringIO()) as out):
            with self.assertRaises(SystemExit) as refused:
                cli.main(['progress', '--items', 'R2,R5,R8', '--words', 'The barrel too.'])
        self.assertEqual(out.getvalue(), '', 'refused before any report')
        self.assertIn('--items, --words go with --define, so nothing changed', str(refused.exception))
        self.assertIn('colony progress --define M1 --items R2,R5,R8 --words', str(refused.exception))
        self.assertEqual(progress.current(self.root)['items'], ['R2', 'R5'])
        with (patch.object(board, 'root_of', return_value=self.root), patch.object(continuation, 'tick'),
              redirect_stdout(io.StringIO())):
            self.assertEqual(cli.main(['progress', '--define', 'M1', '--items', 'R2,R5,R8', '--words', 'The barrel too.']), 0)
        barrel = progress.current(self.root)
        self.assertEqual((barrel['items'], barrel['outcome'], barrel['definition'], barrel['words']),
                         (['R2', 'R5', 'R8'], 'Water log and compost', 'Both work', 'The barrel too.'),
                         'items added keep what done means unless it is restated')

    def test_define_explains_whole_items_before_start_and_ready_names_only_unfinished_items(self):
        with (patch.object(board, 'root_of', return_value=self.root), patch.object(continuation, 'tick'),
              redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as notice):
            self.assertEqual(cli.main(['progress', '--define', 'M1', '--items', 'R2,R3',
                                       '--outcome', 'Watering plan', '--done', 'Decide the log format only']), 0)
        self.assertIn('--ready requires every included item', notice.getvalue())
        self.assertIn('--done cannot exclude part of an item', notice.getvalue())
        self.assertIsNone(progress.current(self.root))
        progress.start(self.root, 'M1-R2-R3', source=self.root)
        (self.root / 'ROADMAP.md').write_text(PLAN.replace('[ ] R2', '[?] R2'))
        with self.assertRaisesRegex(ValueError, r'roadmap: R3\.$'):
            progress.ready(self.root, 'plan.md', self.initial, 'Format checked')
        self.assertEqual(progress.current(self.root)['state'], 'active')

    def test_a_version_waiting_on_the_persons_review_is_not_restated(self):
        c = self.completed_candidate()
        progress.pause(self.root, True, by=self.root)
        with self.assertRaisesRegex(ValueError, r"review"):
            progress.define(self.root, 'M1', 'Water log keeps a week', 'Seven days', items=['R2'], words='A week.')
        self.assertEqual(progress.current(self.root)['definition'], c['definition'])

    def test_browser_duplicate_folder_asks_role_before_mutation(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), board.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        url = f'http://127.0.0.1:{server.server_address[1]}'
        try:
            request = urllib.request.Request(url + '/add', data=urllib.parse.urlencode(dict(path=str(self.root), provider='codex')).encode())
            with urllib.request.urlopen(request) as response:
                page = response.read().decode()
            self.assertIn('Add helper', page)
            self.assertIn('Switch lead', page)
            self.assertIsNone(lead.group(self.root))
            self.assertEqual(board.project_settings(self.root)[0]['provider'], 'claude')
        finally:
            server.shutdown(); server.server_close(); thread.join()

    def test_a_versions_hold_shows_only_while_it_holds_and_points_to_the_decision_where_it_waits(self):
        from colony import hours
        # within the person's hours: outside them a new decision is held for morning, and holds nothing yet
        afternoon = time.mktime(time.localtime()[:3] + (14, 0, 0, 0, 0, -1))
        for held in (patch.object(hours, 'clock', return_value=afternoon),
                     patch.object(board, 'now', return_value=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(afternoon)))):
            held.start()
            self.addCleanup(held.stop)
        self.pair()
        c = progress.define(self.root, 'M1', 'Useful garden', 'Works', items=['R2'])
        mine = str(self.root.resolve())
        lead.update(self.root, lambda g: g['goals'].__setitem__(mine, {'hold': 'blocking decision'}))   # an old record
        page = board.render(board.registry(), 0)          # (R262) versions are the project's state: its Overview
        self.assertIn('<summary>1 planned version</summary>', page, 'a version to start, folded on the Overview')
        self.assertIn('Start selected version', page)
        self.assertNotIn('blocking decision', page, 'the record of a past hold is not a hold')
        road = board.render(board.registry(), 0, 'roadmap')
        self.assertNotIn('Start selected version', road, 'the Roadmap holds the plan alone')
        self.assertIn('Switch lead', board.settings_panel(0, board.projects(board.registry())[0]), 'who leads is one of its settings')
        with patch.object(continuation, 'tick'):
            progress.start(self.root, c['id'])
            gate = board.add_gate(self.helper, 'Which soil?')      # a decision in the helper holds the shared version
        page = board.render(board.registry(), 0)
        self.assertIn('Held: blocking decision', page)
        self.assertIn("Waiting on you in <a href='/?n=garden-codex'>garden-codex</a>: Which soil?", page)
        waiting = board.waiting_html(0, self.root)
        self.assertIn('holds this version', waiting, "the lead's own Waiting on you points to it")
        self.assertIn('Which soil?', waiting)
        with patch.object(continuation, 'tick'):
            board.answer_gate(self.helper, gate['id'], 'loam', tell=False)
        self.assertNotIn('Held:', board.render(board.registry(), 0))
        self.assertNotIn('holds this version', board.waiting_html(0, self.root))
        def accepted(g):
            g['active_checkpoint'] = None
            for x in g['checkpoints']:
                x['state'] = 'accepted'
        lead.update(self.root, accepted)
        self.assertNotIn('Versions', board.render(board.registry(), 0, 'roadmap'), 'every version accepted: nothing to show')

    def make_build(self):
        from colony import builds
        self.pair()
        version = progress.define(self.root, 'M1', 'Garden log', 'Water logged', items=['R2'])
        progress.start(self.root, version['id'])
        (self.root / 'ROADMAP.md').write_text(PLAN.replace('- [ ] R2', '- [?] R2'))
        site = self.root / 'site'
        site.mkdir()
        (site / 'index.html').write_text('<h1>Garden</h1><script src="app.js"></script>')
        (site / 'app.js').write_text('document.title="Water";')
        (site / 'private.js').write_text('excluded')
        (site / 'link.js').symlink_to('private.js')
        commit = self.commit(self.root, 'First build')
        lead.tested(self.root, commit, 'checked')
        ref = builds.freeze(self.root, 'site', ['index.html', 'app.js'], commit)
        return site, commit, ref

    def test_fixed_build_review_preserves_page_assets_and_verdict_when_work_continues(self):
        from colony import builds
        site, commit, ref = self.make_build()
        review = progress.ready(self.root, ref, commit, 'checked', ask='Is the garden log clear?')
        self.assertEqual(review['candidate']['artifact_hash'], ref[6:])
        link = builds.href(ref)
        self.assertTrue(board.trying(progress.waiting(self.root)))
        from colony import inbox
        ready = inbox.html(board.registry(), part='try')
        self.assertIn(link, ready)
        self.assertIn('Review builds stay fixed', ready)
        self.assertNotIn(link, inbox.html(board.registry(), part='needs'))
        for page in (board.waiting_html(0, self.root), board.apps_sheet(board.registry())):
            self.assertIn(link, page)
            self.assertIn(commit[:9], page)
        next_version = progress.define(self.root, 'M2', 'Share', 'Shared', items=['R4'])
        progress.start(self.root, next_version['id'])
        (site / 'index.html').write_text('New garden')
        (site / 'app.js').write_text('document.title="Changed";')
        later = self.commit(self.root, 'Next build')
        lead.tested(self.root, later, 'checked')
        newer = builds.freeze(self.root, 'site', ['app.js', 'index.html'], later)
        self.assertNotEqual(ref, newer)
        self.assertIn(link, board.apps_sheet(board.registry()))
        self.assertNotIn(builds.href(newer), board.apps_sheet(board.registry()))
        server = ThreadingHTTPServer(('127.0.0.1', 0), board.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        def get(at):
            return urllib.request.urlopen(f'http://127.0.0.1:{server.server_address[1]}' + at)
        for build, title, script in [(ref, b'Garden', b'Water'), (newer, b'New garden', b'Changed'), (ref, b'Garden', b'Water')]:
            url = builds.href(build)
            with get(url) as response:
                self.assertIn(b'sandbox="allow-scripts"', response.read())
            with get(url + 'files/index.html') as response:
                self.assertIn(title, response.read())
                self.assertIn('sandbox allow-scripts;', response.headers['Content-Security-Policy'])
            with get(url + 'files/app.js') as response:
                self.assertIn(script, response.read())
        for bad in ('private.js', '../app.js', 'link.js', '%2e%2e/index.html'):
            with self.assertRaises(urllib.error.HTTPError) as err:
                get(link + 'files/' + bad)
            self.assertEqual(err.exception.code, 404)
        with patch.object(builds.tailscale, 'own_device', return_value=False):
            for suffix in ('', 'files/index.html', 'files/app.js'):
                with self.assertRaises(urllib.error.HTTPError) as err:
                    get(link + suffix)
                self.assertEqual(err.exception.code, 403)
        progress.decide(self.root, review['candidate']['id'], 'approve')
        self.assertNotIn(link, board.apps_sheet(board.registry()))
        with get(link) as response:
            self.assertIn(commit[:9].encode(), response.read())
        builds.path(ref[6:]).unlink()
        for suffix in ('', 'files/index.html', 'files/app.js'):
            with self.assertRaises(urllib.error.HTTPError) as err:
                get(link + suffix)
            self.assertEqual(err.exception.code, 404)

    def test_fixed_build_rejects_unlisted_inputs_wrong_commit_stale_card_and_damaged_copy(self):
        from colony import builds
        site, commit, ref = self.make_build()
        for bad in ('../site/app.js', 'link.js', '.secret.js', 'absent.css', 'index.html', '/index.html'):
            with self.assertRaises(ValueError):
                builds.freeze(self.root, 'site', ['index.html', bad], commit)
        old = builds.freeze(self.root, 'site', ['index.html'], commit)
        first = progress.ready(self.root, old, commit, 'checked', ask='Is this usable?')
        second = progress.ready(self.root, ref, commit, 'checked', ask='Is this usable?')
        for action in ('approve', 'changes'):
            with self.assertRaisesRegex(ValueError, 'no longer current'):
                progress.decide(self.root, first['candidate']['id'], action)
        (site / 'app.js').write_text('changed')
        later = self.commit(self.root, 'Another build')
        different = builds.freeze(self.root, 'site', ['index.html', 'app.js'], later)
        with self.assertRaisesRegex(ValueError, 'exact commit'):
            progress.ready(self.root, different, commit, 'checked', ask='Is this usable?')
        file = builds.path(ref[6:])
        file.write_bytes(file.read_bytes() + b'x')
        self.assertIsNotNone(progress.stale(self.root, second))
        with self.assertRaisesRegex(ValueError, 'changed or moved'):
            progress.decide(self.root, second['candidate']['id'], 'approve')
        file.unlink()
        self.assertNotIn(builds.href(ref), board.apps_sheet(board.registry()))

    def test_candidate_can_be_read_and_decided_from_the_browser(self):
        self.pair()
        c = progress.define(self.root, 'M1', 'Useful garden', 'Works', items=['R2'])
        progress.start(self.root, c['id'])
        path = self.root / 'ROADMAP.md'; path.write_text(PLAN.replace('- [ ] R2', '- [?] R2'))
        commit = self.commit(self.root, 'Completed R2'); lead.tested(self.root, commit, 'all passed')
        artifact = self.root / 'deliverable.txt'; artifact.write_text('Completed garden document')
        c = progress.ready(self.root, str(artifact), commit, 'all passed', ask='Does it work as you expect?')
        candidate = c['candidate']['id']
        card = board.waiting_html(0, self.root)
        # (R197) carrying on is what an approval does unless the person stops it: the first choice, and pausing is named
        self.assertIn("After approval <select name='next'><option value=''>Carry on with the roadmap</option>", card)
        self.assertIn(f"<option value='{progress.PAUSE}'>Pause after this one</option></select>", card)
        server = ThreadingHTTPServer(('127.0.0.1', 0), board.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        url = f'http://127.0.0.1:{server.server_address[1]}'
        try:
            with urllib.request.urlopen(url + '/progress/artifact?p=0&candidate=' + candidate) as response:
                self.assertEqual(response.read().decode(), 'Completed garden document')
            request = urllib.request.Request(url + '/progress/decision', data=urllib.parse.urlencode(dict(p=0, candidate='old', action='approve')).encode())
            with self.assertRaises(urllib.error.HTTPError) as rejected:
                urllib.request.urlopen(request)
            self.assertEqual(rejected.exception.code, 409)
            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *args): return None
            request = urllib.request.Request(url + '/progress/decision', data=urllib.parse.urlencode(dict(p=0, candidate=candidate, action='approve')).encode())
            with self.assertRaises(urllib.error.HTTPError) as redirect:
                urllib.request.build_opener(NoRedirect).open(request)
            self.assertEqual(redirect.exception.code, 303)
            self.assertIsNone(progress.current(self.root))
            self.assertEqual(board.items(board.roadmap(self.root))['R2']['state'], 'done')
            receipt = url + '/progress/artifact?p=0&candidate=' + candidate
            with urllib.request.urlopen(receipt) as response:
                self.assertEqual(response.read(), artifact.read_bytes())
                self.assertEqual(response.headers['Content-Security-Policy'], 'sandbox')
            with self.assertRaises(urllib.error.HTTPError) as decided:
                urllib.request.urlopen(request)
            self.assertEqual(decided.exception.code, 409)
            artifact.write_text('A later revision')
            with self.assertRaises(urllib.error.HTTPError) as changed:
                urllib.request.urlopen(receipt)
            self.assertEqual(changed.exception.code, 409)
        finally:
            server.shutdown(); server.server_close(); thread.join()


if __name__ == '__main__':
    unittest.main()
