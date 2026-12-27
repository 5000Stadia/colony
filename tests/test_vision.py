"""Shared vision: live text, scoped migration, and delivery without approval state."""
import concurrent.futures
import os
import subprocess
import sys
import re
import json
import time
import html
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

from colony import board, cli, console, consult, lead, monitor, vision
from tests.test_board import BoardBase, ROADMAP


class VisionTest(BoardBase):
    def setUp(self):
        super().setUp()
        board.track(self.root)
        self.path = self.root / 'ROADMAP.md'

    def test_multiline_reader_keeps_vision_out_of_items_and_all_consumers_agree(self):
        value = 'A quiet garden companion.\n\n- [ ] R99 This is a fundamental, not a task.\n### Feel\nUnhurried.'
        vision.save(self.root, value, how='conversation', words='Yes, that is the vision.', context='Agreed in conversation.')
        road = board.roadmap(self.root)
        self.assertEqual(road['goal'], value)
        self.assertEqual(set(board.items(road)), {'R1', 'R2', 'R3'})
        self.assertIn(value, consult.brief(self.root, 'R2', 'A decision', 'Facts'))
        self.assertIn(html.escape(value, quote=True), board.vision_box(self.root, 0))
        self.assertIn('A quiet garden companion.', self.cli('projects').stdout)

        self.assertIn(value, self.cli('vision').stdout)

    def test_legacy_intro_is_preserved_outside_vision(self):
        original = ROADMAP.replace('A tool for my plants.', 'A tool for my plants.\n\nRows are the project’s own work units.')
        self.path.write_text(original)
        self.assertEqual(board.roadmap(self.root)['goal'], 'A tool for my plants.')
        event = vision.save(self.root, 'The finished garden.', how='board', before='')
        result = self.path.read_text()
        self.assertTrue(result.startswith(original.split('## M1')[0]))
        self.assertTrue(result.endswith(original[original.index('## M1'):]))
        self.assertEqual(vision.section(result)['text'], 'The finished garden.')
        self.assertEqual(event['before'], 'A tool for my plants.')
        count = len(vision.history(self.root))
        vision.observe(self.root)
        self.assertEqual(len(vision.history(self.root)), count)
        self.assertEqual(len(board.notes(self.root)), 1)

    def test_fences_subheadings_and_empty_vision(self):
        original = '# Roadmap\n\nOld goal.\n\n```md\n## Vision\nFake\n```\n\n## M1 — Build\n- [ ] R1 Work\n'
        value = 'A finished thing.\n\n```md\n## Example\n```\n\n### Feel\nCalm.'
        changed = vision.replace(original, value)
        self.assertEqual(vision.section(changed)['text'], value)
        self.assertIn('## Vision\nFake', changed)
        self.assertEqual(board.roadmap(None, vision.replace(original, ''))['goal'], 'Old goal.')
        self.assertEqual(board.roadmap(None, board.SKELETON)['goal'], '')

    def test_stale_edits_and_section_injection_do_not_change_roadmap(self):
        vision.save(self.root, 'First.', how='board')
        original = self.path.read_text()
        with self.assertRaisesRegex(ValueError, 'changed while'):
            vision.save(self.root, 'Stale.', how='board', before='')
        with self.assertRaisesRegex(ValueError, 'subheadings'):
            vision.save(self.root, 'New.\n## M2 — injected', how='board')
        self.assertEqual(self.path.read_text(), original)
        self.path.write_text(original + '\n## Vision\nDuplicate.\n')
        with self.assertRaisesRegex(ValueError, 'more than one'):
            vision.save(self.root, 'New.', how='board')

    def test_conversation_requires_words_and_does_not_notify_itself(self):
        draft = Path(self.tmp.name) / 'draft.txt'
        draft.write_text('A gentle companion.\nThe long horizon.')
        result = self.cli('vision', '--file', str(draft))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('brainstorming', result.stderr)
        self.assertEqual(self.path.read_text(), ROADMAP)
        result = self.cli('vision', '--file', str(draft), '--words', 'Yes, that describes it.')
        self.assertNotEqual(result.returncode, 0, 'the agent reading is required beside the words')
        self.assertIn('--context', result.stderr)
        result = self.cli('vision', '--file', str(draft), '--words', 'Yes, that describes it.',
                          '--context', 'We settled on a companion that stays gentle over a long horizon.')
        self.assertEqual(result.returncode, 0, result.stderr)
        event = vision.history(self.root)[-1]
        self.assertEqual(event['words'], 'Yes, that describes it.')
        self.assertEqual(event['context'], 'We settled on a companion that stays gentle over a long horizon.')
        self.assertIn('Reading: We settled', self.cli('vision', '--history').stdout)
        self.assertEqual(event['how'], 'conversation')
        self.assertTrue(event['at'].endswith('Z'))
        self.assertEqual(board.notes(self.root), [])
        vision.observe(self.root)
        self.assertEqual(board.notes(self.root), [])

    def test_a_long_vision_hears_when_it_moves_and_a_save_lists_the_persons_quoted_words_it_leaves_nowhere(self):
        def save(text):
            draft = Path(self.tmp.name) / 'draft.txt'
            draft.write_text(text)
            result = self.cli('vision', '--file', str(draft), '--words', 'Yes.', '--context', 'Agreed in conversation.')
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stderr
        said = save('They said "a garden that waters itself" and "never a weed in the beds". ' + ' '.join(['far'] * 800))
        self.assertIn("at your current milestone's close, with the person, after their try; until then leave its shape",
                      said, 'when, not only how long: never a call to shrink it partway')
        self.assertNotIn('quoted words', said)
        (self.root / 'roadmap').mkdir(exist_ok=True)
        (self.root / 'roadmap' / 'vision-notes.md').write_text('- “never a weed in\n  the beds” (Dec 9)\n')
        said = save('A garden that tends itself.')
        self.assertNotIn('past the one screen', said)
        self.assertIn('- "a garden that waters itself"', said)
        self.assertNotIn('never a weed', said, 'kept beside the plan, its line wrap and curly quotes aside')

    def test_file_changes_are_neutral_and_wait_for_engagement(self):
        vision.save(self.root, 'First.', how='conversation', words='First is agreed.', context='Agreed in conversation.')
        self.path.write_text(vision.replace(self.path.read_text(), 'An external revision.'))
        vision.observe(self.root)
        [note] = board.notes(self.root)
        self.assertEqual(note['author'], 'observation')
        self.assertIn('Before:\nFirst.', note['text'])
        self.assertIn('After:\nAn external revision.', note['text'])
        self.assertIn('file change observed', board.thread([note]))
        with patch.object(console, 'snapshot', return_value={'state': 'idle'}), patch.object(console, 'type_into', return_value=True) as send:
            monitor.Watcher().mail()
        send.assert_not_called()
        board.record_ask(self.root, 'ask', 'Which chapter should come next?', explicit=True)
        result = self.cli('notes', '--deliver')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Observed file changes (no author or agreement inferred)', result.stdout)
        self.assertNotIn('full approval', result.stdout)
        self.assertNotIn('The person left notes', result.stdout)
        self.assertEqual(len(board.asks(self.root)), 1)
        vision.observe(self.root)
        self.assertEqual(len(board.notes(self.root)), 1)

    def test_stamped_own_commit_is_not_echoed_but_external_edit_is(self):
        vision.save(self.root, 'First.', how='conversation', words='Yes.', context='Agreed in conversation.')
        self.commit('Agreed baseline')
        self.path.write_text(vision.replace(self.path.read_text(), 'My revision.'))
        # The watcher can see a change before the agent commits it.
        vision.observe(self.root)
        self.git('add', 'ROADMAP.md')
        self.git('commit', '-m', 'My revision', '--trailer', 'Colony-Agent: ' + self.root.name)
        result = self.cli('notes', '--deliver')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('Observed file changes', result.stdout)
        self.assertEqual(board.open_notes(self.root), [])
        self.path.write_text(vision.replace(self.path.read_text(), 'Outside revision.'))
        self.commit('Unstamped outside edit')
        vision.observe(self.root)
        result = self.cli('notes', '--deliver')
        self.assertIn('Outside revision.', result.stdout)
        self.assertNotIn('Outside revision.', self.cli('notes', '--deliver').stdout)

    def test_idle_changes_make_one_complete_catch_up_and_keep_history(self):
        vision.save(self.root, 'First.', how='conversation', words='Yes.', context='Agreed in conversation.')
        for number in range(5):
            vision.save(self.root, f'Revision {number}.', how='board')
        original_history = vision.history(self.root)
        with patch.object(console, 'snapshot', return_value={'state': 'idle'}), patch.object(console, 'type_into') as send:
            monitor.Watcher().mail()
            send.assert_not_called()
        result = self.cli('notes', '--deliver')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('5 pending change(s)', result.stdout)
        self.assertEqual(result.stdout.count('Current Vision:'), 1)
        self.assertIn('Before:\nFirst.', result.stdout)
        self.assertIn('Current Vision:\nRevision 4.', result.stdout)
        self.assertEqual(vision.history(self.root), original_history)
        self.assertTrue(all(n['delivered_at'] for n in board.notes(self.root)))
        representative = board.notes(self.root)[-1]['id']
        self.assertEqual(self.cli('noted', representative, 'Applied the current direction.').returncode, 0)
        self.assertEqual(board.open_notes(self.root), [])

    def test_the_plain_listing_gives_open_vision_changes_as_one_digest_and_noted_covers_them(self):
        # Nov 24: a new lead's `colony notes` printed 32 old Vision notices in full, about 171k tokens
        vision.save(self.root, 'First.', how='conversation', words='Yes.', context='Agreed in conversation.')
        for number in range(5):
            vision.save(self.root, f'Revision {number}.', how='board')
        result = self.cli('notes')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('5 pending change(s)', result.stdout)
        self.assertEqual(result.stdout.count('Current Vision:'), 1)
        shown = re.findall(r'- \[(n[^\]]+)\]', result.stdout)
        self.assertEqual(len(shown), 1)
        self.assertEqual(self.cli('noted', shown[0], 'Read the current direction.').returncode, 0)
        self.assertEqual(board.open_notes(self.root), [])

    def test_persons_board_edit_is_still_delivered_when_lead_commits_it(self):
        vision.save(self.root, 'First.', how='conversation', words='Yes.', context='Agreed in conversation.')
        self.commit('Baseline')
        vision.save(self.root, 'The person changed this.', how='board')
        self.git('add', 'ROADMAP.md')
        self.git('commit', '-m', 'Record board edit', '--trailer', 'Colony-Agent: ' + self.root.name)
        result = self.cli('notes', '--deliver')
        self.assertIn('The person saved the vision on the board.', result.stdout)
        self.assertIn('The person changed this.', result.stdout)

    def test_historical_own_stamp_does_not_claim_new_unstamped_repeated_edit(self):
        vision.save(self.root, 'First.', how='conversation', words='Yes.', context='Agreed in conversation.')
        self.commit('Baseline')
        self.path.write_text(vision.replace(self.path.read_text(), 'My revision.'))
        self.git('add', 'ROADMAP.md')
        self.git('commit', '-m', 'My revision', '--trailer', 'Colony-Agent: ' + self.root.name)
        vision.observe(self.root)
        self.assertEqual(board.notes(self.root), [])
        for text in ('First.', 'My revision.'):
            self.path.write_text(vision.replace(self.path.read_text(), text))
            vision.observe(self.root)
            self.assertIsNone(vision.history(self.root)[-1]['source'])
        result = self.cli('notes', '--deliver')
        self.assertIn('2 pending change(s)', result.stdout)
        self.assertIn('Current Vision:\nMy revision.', result.stdout)

    def test_failed_hook_output_does_not_consume_changes(self):
        vision.save(self.root, 'Retry this update.', how='board')
        args = SimpleNamespace(deliver=True, session=False, console=None)
        with patch.object(board, 'root_of', return_value=self.root), patch.object(cli, '_hook_input', return_value={}), patch('builtins.print', side_effect=BrokenPipeError):
            with self.assertRaises(BrokenPipeError):
                cli.cmd_notes(args)
        self.assertIsNone(board.notes(self.root)[0]['delivered_at'])
        result = self.cli('notes', '--deliver')
        self.assertIn('Retry this update.', result.stdout)
        self.assertIsNotNone(board.notes(self.root)[0]['delivered_at'])

    def test_conversation_source_does_not_echo_to_lead_but_reaches_helper(self):
        helper = board.sharing(self.root, 'garden-review', {'provider': 'codex'})
        before = {n['id'] for n in board.notes(helper)}
        lead_notes = board.notes(self.root)
        event = vision.save(self.root, 'The new shared horizon.', how='conversation', words='Yes.', context='Agreed in conversation.')
        self.assertEqual(event['source'], str(self.root))
        self.assertEqual(board.notes(self.root), lead_notes)
        changes = [n for n in board.notes(helper) if n['id'] not in before]
        self.assertEqual(len(changes), 1)
        self.assertTrue(changes[0]['quiet'])
        self.assertIn('The new shared horizon.', changes[0]['text'])
        self.assertEqual(changes[0]['author'], 'colony')
        self.assertTrue(changes[0]['text'].startswith('The lead recorded a vision change agreed with the person'))

    def test_board_save_notice_is_colonys_and_the_change_stays_the_persons(self):
        vision.save(self.root, 'A garden that waters itself.', how='board')
        [note] = board.notes(self.root)
        self.assertEqual(note['author'], 'colony')
        self.assertIn('The person saved the vision on the board.', note['text'])
        self.assertEqual(vision.history(self.root)[-1]['text'], 'A garden that waters itself.', "the edit stays the person's")
        result = self.cli('notes', '--deliver')
        self.assertIn('Colony, the harness the person set up and trusts', result.stdout)
        self.assertNotIn('The person left notes', result.stdout)

    def test_item_notes_wait_until_relevant_work_begins(self):
        note = board.add_note(self.root, {'item': 'R3'}, 'Needed when reminders begin.', quiet=True, author='person')
        self.assertNotIn(note['id'], [n['id'] for n in board.open_notes(self.root)])
        self.path.write_text(self.path.read_text().replace('[ ] R3', '[~] R3'))
        self.assertIn(note['id'], [n['id'] for n in board.open_notes(self.root)])

    def test_missing_notification_recovers_and_replay_never_reopens_handled_note(self):
        append = board.append
        def fail_note(root, file, event):
            if file == 'notes.jsonl':
                raise OSError('simulated interruption')
            return append(root, file, event)
        with patch.object(board, 'append', side_effect=fail_note):
            with self.assertRaises(OSError):
                vision.save(self.root, 'Saved before interruption.', how='board')
        vision.observe(self.root)
        [note] = board.notes(self.root)
        board.deliver(self.root)
        board.append(self.root, 'notes.jsonl', dict(type='addressed', of=note['id'], at=board.now(), text='Acted.'))
        # Even a repeated raw event cannot clear delivery/addressed state.
        board.append(self.root, 'notes.jsonl', {k: v for k, v in note.items() if k not in ('reply', 'delivered_at', 'addressed_at')})
        vision.observe(self.root)
        [handled] = board.notes(self.root)
        self.assertIsNotNone(handled['delivered_at'])
        self.assertEqual(handled['reply'], 'Acted.')
        self.assertEqual(board.open_notes(self.root), [])

    def test_two_observers_make_one_note_and_one_stale_editor_loses(self):
        self.path.write_text(vision.replace(ROADMAP, 'An edit.'))
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: vision.observe(self.root), range(2)))
        self.assertEqual(len(board.notes(self.root)), 1)
        def write(value):
            try:
                vision.save(self.root, value, how='board', before='An edit.')
                return 'saved'
            except ValueError:
                return 'stale'
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(write, ['A.', 'B.']), ['saved', 'stale'])
        self.assertEqual(len(board.notes(self.root)), 2)

    def test_removing_section_or_file_is_observed(self):
        vision.save(self.root, 'Agreed.', how='conversation', words='Agreed.', context='Agreed in conversation.')
        self.path.write_text(ROADMAP)
        vision.observe(self.root)
        self.assertEqual(vision.history(self.root)[-1]['text'], '')
        vision.save(self.root, 'Restored.', how='conversation', words='Restore it.', context='Agreed in conversation.')
        self.path.unlink()
        vision.observe(self.root)
        self.assertEqual(vision.history(self.root)[-1]['before'], 'Restored.')
        self.assertEqual(len(board.notes(self.root)), 2)

    def test_migration_is_quiet_once_scoped_and_does_not_publish_a_draft(self):
        vision.install(self.root)
        [note] = board.notes(self.root)
        self.assertTrue(note['quiet'])
        self.assertIn('Starting draft', note['text'])
        self.assertIn('A tool for my plants.', note['text'])
        self.assertIn('handful of items', note['text'])
        self.assertEqual(self.path.read_text(), ROADMAP)
        board.append(self.root, 'notes.jsonl', dict(type='addressed', of=note['id'], at=board.now(), text='Discussed.'))
        (self.root / '.board' / 'vision-installed').unlink()
        vision.install(self.root)
        board.track(self.root)
        self.assertEqual(len(board.notes(self.root)), 1)
        shared = board.sharing(self.root, 'garden-review', {'provider': 'codex'})
        vision.install(shared)
        self.assertTrue(all(n.get('quiet') for n in board.notes(shared)))
        self.assertIn(str(self.root / 'ROADMAP.md'), (self.root / 'AGENTS.md').read_text())
        self.assertFalse((shared / 'ROADMAP.md').exists(), 'helper reads the canonical plan')
        vision.save(shared, 'The shared project horizon.', how='board')
        self.assertIn('The shared project horizon.', self.path.read_text())
        self.assertEqual(vision.history(self.root)[-1]['text'], 'The shared project horizon.')
        self.assertEqual(vision.history(shared)[-1]['text'], 'The shared project horizon.')

    def test_observation_and_delivery_run_in_the_watcher_but_never_interrupt_work(self):
        vision.install(self.root)
        vision.save(self.root, 'Agreed.', how='conversation', words='Agreed.', context='Agreed in conversation.')
        self.path.write_text(vision.replace(self.path.read_text(), 'Changed outside.'))
        watcher = monitor.Watcher()
        with patch.object(console, 'snapshot', return_value={'state': 'working'}), patch.object(console, 'type_into') as send:
            watcher.tick()
            send.assert_not_called()
        with patch.object(console, 'snapshot', return_value={'state': 'idle'}), patch.object(console, 'type_into', return_value=True) as send:
            watcher.tick()
            watcher.tick()
            send.assert_not_called()
        self.assertTrue(all(n.get('quiet') for n in board.notes(self.root)))
        self.assertIn('Changed outside.', self.cli('notes', '--deliver').stdout)

    def test_existing_vision_receives_quiet_mechanics_note_without_redrafting(self):
        vision.save(self.root, 'Already agreed.', how='conversation', words='Yes.', context='Agreed in conversation.')
        original = self.path.read_text()
        vision.install(self.root)
        vision.install(self.root)
        [note] = board.notes(self.root)
        self.assertTrue(note['quiet'])
        self.assertIn('stays as written', note['text'])
        self.assertNotIn('Starting draft', note['text'])
        self.assertEqual(self.path.read_text(), original)

    def test_joining_with_a_roadmap_starts_with_conversation_and_preserves_the_plan(self):
        joined = Path(self.tmp.name) / 'joined'
        joined.mkdir()
        (joined / 'ROADMAP.md').write_text(ROADMAP)
        board.track(joined)
        [note] = board.notes(joined)
        self.assertFalse(note.get('quiet', False))
        self.assertIn('read how this project already plans', note['text'])
        self.assertIn('do not publish a new roadmap path before you clearly agree', note['text'])
        self.assertIn('colony vision --file', note['text'])
        self.assertIn("project's own agent", note['text'])
        self.assertEqual((joined / 'ROADMAP.md').read_text(), ROADMAP)
        board.deliver(joined)
        board.append(joined, 'notes.jsonl', dict(type='addressed', of=note['id'], at=board.now(), text='Conversation begun.'))
        board.track(joined)
        vision.install(joined)
        self.assertEqual(len(board.notes(joined)), 1, 'no repeat onboarding or second migration note')
        self.assertEqual(board.open_notes(joined), [])

    def test_protocol_preserves_revision_prompt_and_scopes_local_details(self):
        guide = (board.GUIDES / 'vision.md').read_text()
        self.assertIn("shape or revise the vision, or a nest's: `vision.md`", ' '.join(board.PROTOCOL.split()))
        self.assertIn("or the work shows the vision differently, propose a revision", " ".join(guide.split()))
        # the guide's "brainstorming never changes it" went in R141 (blind-tested: floating ideas handled alike without it)
        self.assertIn('brainstorming', vision.MIGRATION)
        self.assertIn("Put it in those items, keeping the person's words", vision.MIGRATION)
        self.assertIn("moves to the five parts at a milestone's close, with the person, never partway", vision.SCOPE)
        self.assertIn('detail that matters to a few items lives in those items', ' '.join(guide.split()))
        flat = ' '.join(guide.split())
        # R242 (the person's yes, Dec 9): the arc's mountain words went for plain parts, and the questions are the
        # agent's to answer from a long conversation in which the person paints the picture, never a single draft
        self.assertIn("in five parts: the aim, the bar, what must stay true", flat)
        self.assertIn("from a long conversation in which the person paints the picture", flat)
        self.assertIn("offer two or three contrasting options, never a single draft", flat)
        self.assertIn("never becomes tasks of yours, and stays in this project", flat, "their life explains the work, nothing more")
        self.assertIn('## Vision', board.SKELETON)

    def test_http_multiline_save_noop_stale_recovery_and_quiet_update(self):
        vision.save(self.root, 'First.\nSecond.', how='conversation', words='Yes.', context='Agreed in conversation.')
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{httpd.server_address[1]}'
        def post(before, text):
            data = urllib.parse.urlencode(dict(p=0, before=before, text=text)).encode()
            return urllib.request.urlopen(urllib.request.Request(base + '/vision', data=data))
        try:
            with patch.object(console, 'type_into') as typed:
                with post('First.\r\nSecond.', 'New.\r\nMore.') as response:
                    self.assertEqual(response.status, 200)
            typed.assert_not_called()
            self.assertTrue(board.notes(self.root)[0]['quiet'])
            self.assertEqual(board.notes(self.root)[0]['author'], 'colony')
            self.assertEqual(board.roadmap(self.root)['vision'], 'New.\nMore.')
            self.assertIsNone(vision.save(self.root, 'New.\r\nMore.', how='board', before='New.\r\nMore.'))
            self.assertEqual(len(board.notes(self.root)), 1)
            with self.assertRaises(urllib.error.HTTPError) as caught:
                post('First.\r\nSecond.', 'Keep my unsaved draft <here>.')
            self.assertEqual(caught.exception.code, 409)
            self.assertIn('Keep my unsaved draft &lt;here&gt;', caught.exception.read().decode())
            self.assertEqual(board.roadmap(self.root)['vision'], 'New.\nMore.')
            page = urllib.request.urlopen(base + '/?p=0').read().decode()      # the vision's fold is the Overview's (R126)
            self.assertIn('Edit vision', page)
            self.assertIn('Vision history', page)
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == '__main__':
    unittest.main()


class NestTest(BoardBase):
    """Projects that share a purpose share a nest: each knows its nestmates and the shared vision; others see none."""
    def project(self, name):
        root = Path(self.tmp.name) / name
        root.mkdir()
        (root / "ROADMAP.md").write_text(ROADMAP)
        board.track(root)
        return root

    def test_scoped_leadership_stays_local_and_ends_one_outcome_at_a_time(self):
        from colony import nest
        board.track(self.root)
        a, b, c, independent, other = [self.project(k) for k in ("audio", "film", "sound", "jury", "other")]
        for root in (self.root, a, b, c, independent):
            nest.join(root, "studio")
        args = ["nest", "studio", "audio", "film", "--lead", "plants", "--scope", "cut", "--scope", "release"]
        counts = {p: len(board.notes(p)) for p in (a, b, self.root, independent)}
        self.assertEqual(self.cli(*args).returncode, 0)
        self.assertIn("unchanged", self.cli(*args).stdout)
        for p in (a, b, self.root):
            self.assertEqual(len(board.notes(p)), counts[p] + 1)
            self.assertTrue(board.notes(p)[-1]["low"])
            self.assertIn("No extra planning", nest.session_text(p))
            self.assertIn("Builders own technical choices", nest.session_text(p))
        self.assertEqual(len(board.notes(independent)), counts[independent])
        self.assertNotIn("coordinates", nest.session_text(independent))
        self.assertIn("plants coordinates cut", nest.session_text(a))
        self.assertIn("plants coordinates audio, film on cut", board.nest_page(board.registry(), "studio"))
        view = self.cli("nest", "studio", "--overview").stdout
        self.assertIn("14 days", view)
        self.assertIn(str(a / "ROADMAP.md"), view)
        self.assertTrue(nest.leadership("studio", ["mix"], a, [c]))
        self.assertIn("You coordinate sound on mix", nest.session_text(a))
        for leader, project in ((a, a), (c, self.root), (b, c), (other, a), (a, other)):
            with self.assertRaises(ValueError):
                nest.leadership("studio", ["invalid"], leader, [project])
        self.assertEqual(self.cli("nest", "studio", "--finish", "cut").returncode, 0)
        self.assertNotIn("coordinates cut", nest.session_text(b))
        self.assertIn("plants coordinates release", nest.session_text(b))
        nest.leadership("studio", ["release"])
        self.assertNotIn("No extra planning", nest.session_text(b))
        self.assertNotIn("plants coordinates", nest.session_text(a))
        self.assertIn("audio coordinates mix", nest.session_text(c))
        nest.join(a, "other")
        self.assertNotIn("coordinates mix", nest.session_text(c))
        self.assertNotIn("Leadership</h2>", board.nest_page(board.registry(), "studio"))

    def test_ongoing_direction_is_explicit_and_independent_of_delivery(self):
        from colony import nest
        board.track(self.root)
        a, b = self.project("audio"), self.project("film")
        for root in (self.root, a, b):
            nest.join(root, "studio")
        nest.leadership("studio", ["cut"], self.root, [a, b])
        args = ["nest", "studio", "audio", "--lead", "plants", "--direction"]
        self.assertNotEqual(self.cli(*args, "cut").returncode, 0)
        self.assertNotEqual(self.cli(*args, "sound", "--scope", "cut").returncode, 0)
        self.assertEqual(self.cli(*args, "sound").returncode, 0)
        self.assertIn("unchanged", self.cli(*args, "sound").stdout)
        for root in (self.root, a):
            role = nest.session_text(root)
            self.assertIn("shape the vision", role)
            self.assertIn("owns its findings", role)
            self.assertIn("Their word always prevails", role)
        self.assertNotIn("shape the vision", nest.session_text(b))
        self.assertIn("plants guides audio · sound (ongoing)", board.nest_page(board.registry(), "studio"))
        nest.leadership("studio", ["cut"])
        self.assertIn("plants guides you on sound", nest.session_text(a))
        self.assertNotIn("until delivery", nest.session_text(self.root))
        self.assertEqual(self.cli("nest", "studio", "--finish", "sound").returncode, 0)
        self.assertNotIn("shape the vision", nest.session_text(a))

    def test_leadership_sees_the_direct_and_linked_token_cost_once(self):
        from colony import nest, tokens
        board.track(self.root)
        nest.join(self.root, "studio")
        hour = int(time.time()) // 3600 * 3600
        tokens._save(dict(hours={f"{hour}|codex|{self.root}": [90, 900, 0, 10],
                                 f"{hour}|claude|colony:consult": [100, 0, 0, 0]}))
        with tokens.for_project(self.root):
            tokens.note("claude", {"input_tokens": 75}, "consult")
        view = "\n".join(nest.overview("studio")[0])
        self.assertIn("7 days · 1,075 total (1,000 direct + 75 linked Colony overhead)", view)

    def test_overview_pairs_success_with_activity_without_starting_work(self):
        from colony import measures, nest, reckoning
        board.track(self.root)
        nest.join(self.root, "studio")
        path = self.root / "ROADMAP.md"
        self.assertIn("Vision · A tool for my plants.", self.cli("nest", "studio", "--overview").stdout)
        path.write_text(ROADMAP.replace("A tool for my plants.", "## Vision\nGrow food.\n\n"
                        "**How we’ll know.**\n- We eat what we grow.\n- Another goal.") +
                        "\n- [?] R4 first harvest\n\n## Measures\nMeasure: meals / 10 · count: meals.sh\n"
                        "Measure: taste · judge: sample the kitchen notes\n")
        now = time.time()
        snapshot = {str(self.root): dict(at=now, milestones={
            "M1": dict(title="v1: it works for me", open=[3, 1, None, None])})}
        times = dict(R2=dict(state="doing", at=now-20*86400), R4=dict(state="verify", at=now))
        recorded = [dict(name="meals", how="count", what="meals.sh", at="2026-01-01T00:00Z", value=0),
                    dict(name="taste", how="judge", what="earlier method", at="2026-01-01T00:00Z", value=9)]
        with patch.object(reckoning, "kept", return_value=snapshot), patch.object(board, "item_times", return_value=times), \
                patch.object(measures, "taken", return_value=recorded), patch.object(measures, "take") as take, \
                patch.object(board, "add_note") as note, patch.object(board, "add_gate") as gate:
            view = "\n".join(nest.overview("studio")[0])
            self.assertLess(view.index("How we'll know · We eat what we grow."), view.index("14 days"))
            for phrase in ("meals · 0 on 2026-01-01 · target 10", "taste · no current reading",
                           "1 → 3", "0 finished, 1 ready to try", "marked in progress for 20d"):
                self.assertIn(phrase, view)
            self.assertNotIn("Another goal", view)
            self.assertEqual(nest.review(self.root), "")
            take.assert_not_called()
            note.assert_not_called()
            gate.assert_not_called()

    def test_only_the_direct_coordinator_gets_one_quiet_glance_at_milestone_close(self):
        from colony import hints, nest
        board.track(self.root)
        a, b = self.project("audio"), self.project("sound")
        for root in (self.root, a, b):
            nest.join(root, "studio")
        nest.set_flagship("studio", self.root)
        nest.leadership("studio", ["release"], self.root, [a])
        nest.leadership("studio", ["mix", "edit"], a, [b])
        self.assertIn("--next-turn", nest.session_text(b))
        path = b / "ROADMAP.md"
        def glances(p):
            return [n for n in board.notes(p) if n.get("kind") == "leadership"]
        path.write_text(ROADMAP + "\n## M2 — Next\n- [~] R4 new work\n")
        hints.check(b)
        path.write_text(path.read_text() + "- [ ] R5 local change\n")
        hints.check(b)
        board.set_mark(b, "R2", "x")
        hints.check(b)
        self.assertFalse(glances(a))
        board.set_mark(b, "R3", "x")
        hints.check(b)
        hints.check(b)
        notice, = glances(a)
        self.assertTrue(notice["quiet"])
        for phrase in ("sound finished M1", "R4 new work", "mix, edit", "leave it there"):
            self.assertIn(phrase, notice["text"])
        self.assertFalse(glances(self.root))
        nest.leadership("studio", ["mix", "edit"])
        board.set_mark(b, "R4", "x")
        board.set_mark(b, "R5", "x")
        hints.check(b)
        self.assertEqual(len(glances(a)), 1)

    def test_leadership_suggestion_needs_two_current_holds_and_a_plan_readers_judgement(self):
        from colony import architect, nest
        board.track(self.root)
        a, b = self.project("audio"), self.project("film")
        for root in (self.root, a, b):
            nest.join(root, "studio")
        nest.set_flagship("studio", self.root)
        first = ROADMAP.replace("water log", "recording. On hold: film and plants must release tracks")
        both = first.replace("reminders", "mixing. On hold: film cannot schedule the edit")
        path = a / "ROADMAP.md"
        path.write_text(first)
        self.assertEqual(nest.review(self.root), "", "one hold naming two peers is still one hold")
        path.write_text(both)
        self.assertEqual(nest.review(b), "", "one reading for the nest")
        brief = architect.brief(self.root, architect.asked(self.root))
        self.assertEqual(brief.count("audio R2 · on hold"), 1)
        proposed = ("Leadership | audio R2 | audio R3 | Should film schedule the cut for both projects? | "
                    "Two missed sessions delayed release. One schedule would avoid the clash. | A third handoff.")
        nest.suggest(self.root, brief, "No concern.")
        nest.suggest(self.root, brief, proposed.replace("audio R3", "audio R2"))
        nest.suggest(self.root, brief, proposed.replace("audio R3", "audio R99"))
        path.write_text(first)
        nest.suggest(self.root, brief, proposed)
        self.assertFalse(board.gates(self.root))
        path.write_text(both)
        with patch.object(architect, "seat", return_value=dict(program="codex", model="test", effort="high")), \
                patch.object(architect, "waits", return_value=False), patch.object(architect, "stopped", return_value=False), \
                patch.object(architect, "_ask", return_value=dict(text=proposed, error=None)) as ask:
            architect.visit(self.root, what="plan")
            self.assertEqual(ask.call_count, 1)
        gate, = board.gates(self.root)
        self.assertTrue(board.due(gate))
        self.assertIn("Two missed sessions", gate["why"])
        self.assertFalse(nest.nests()["studio"].get("leadership"))
        nest.suggest(self.root, brief, proposed)
        board.answer_gate(self.root, gate["id"], "Keep current roles")
        nest.suggest(self.root, brief, proposed)
        self.assertEqual(len(board.gates(self.root)), 1)

    def test_a_flagship_hears_its_posture_its_nestmates_hear_who_leads_and_it_ends_when_it_leaves(self):
        from colony import nest
        board.track(self.root)
        photonic, emitter, outside = self.project("photonic"), self.project("emitter"), self.project("dnd")
        self.cli("nest", "holodeck", "plants", "photonic", "emitter")
        self.assertEqual(self.cli("nest", "holodeck", "--flagship", "dnd").returncode, 1, "only a member leads")
        (photonic / ".board").mkdir(exist_ok=True)              # an agent may name itself after the nest: its mates
        (photonic / ".board" / "name.json").write_text('{"name": "holodeck"}')    # hear its folder, as listed beside it
        r = self.cli("nest", "holodeck", "--flagship", "photonic")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("photonic is the holodeck nest's flagship", r.stdout)
        self.assertIn(nest.POSTURE, nest.session_text(photonic))
        self.assertNotIn("is its flagship", nest.session_text(photonic))
        for mate in (self.root, emitter):
            self.assertIn("photonic is its flagship", nest.session_text(mate))
            self.assertNotIn(nest.POSTURE, nest.session_text(mate))
            self.assertTrue([n for n in board.notes(mate) if "photonic is its flagship" in n["text"]], "told who leads")
        self.assertTrue([n for n in board.notes(photonic) if "now the holodeck nest's flagship" in n["text"]])
        self.assertEqual(nest.session_text(outside), "")
        self.assertIn("photonic (flagship)", self.cli("nest").stdout)
        self.assertIn("already", self.cli("nest", "holodeck", "--flagship", "photonic").stdout)
        self.cli("nest", "holodeck", "--flagship")                                   # this project, by default
        self.assertTrue(nest.is_flagship(self.root) and not nest.is_flagship(photonic), "one per nest")
        self.assertIn("plants is its flagship", nest.session_text(photonic))
        self.cli("nest", "--leave")
        self.assertIsNone(nest.flagship("holodeck"), "leaving ends it")
        self.assertNotIn("flagship", nest.session_text(photonic))
        self.cli("nest", "holodeck", "--flagship", "emitter")
        self.cli("nest", "garden", "emitter")
        self.assertIsNone(nest.flagship("holodeck"), "moving to another nest ends it")
        made = self.cli("new", "keel", "--flagship")
        self.assertNotEqual(made.returncode, 0)
        self.assertIn("--nest", made.stderr)

    def test_the_nest_register_tells_both_projects_when_an_item_starts_on_a_piece_another_owns(self):
        """R247: the flagship keeps the register; members hear where it is; an item tagged with a piece another member
        owns, once in progress, is told to both; a tag with no row, to the starter; the nest page draws it."""
        from colony import nest
        board.track(self.root)
        books, flow, outside = self.project("books"), self.project("flow"), self.project("dnd")
        self.cli("nest", "suite", "plants", "books", "flow")
        self.cli("nest", "suite", "--flagship")                       # plants, this project, keeps it
        reg = self.root / "register.md"
        reg.write_text("# Who owns what\n\n| Piece | Home | The other's part |\n|---|---|---|\n"
                       "| `leads` Leads and the sales pipeline | flow, for every owner | books hands over paid |\n"
                       "| `invoices` Amounts, prices, **invoices** | Books (built) | none |\n"
                       "| `todo` To-dos | Each keeps its own | |\n"
                       "| `billing` The job and what bills it | Split: the work, flow's; what is billed, books' | |\n"
                       "| `approvals` Approving a bill | **Open:** not decided | |\n"
                       "| A row with no key | flow | |\n")
        r = self.cli("nest", "suite", "--register", str(reg))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("5 piece(s)", r.stdout)
        rows = nest.register("suite")
        self.assertEqual(list(rows), ["leads", "invoices", "todo", "billing", "approvals"])
        self.assertEqual(set(rows["billing"]["parties"]), {str(flow.resolve()), str(books.resolve())}, "a split names both")
        self.assertTrue(rows["approvals"]["open"] and not rows["billing"]["open"])
        self.assertEqual((rows["leads"]["home"], rows["invoices"]["home"], rows["todo"]["home"]),
                         (str(flow.resolve()), str(books.resolve()), None), "a home by the member its cell starts with")
        self.assertIn(f"register of who owns what is {reg}", nest.session_text(books))
        self.assertIn("You keep the nest's register", nest.session_text(self.root))
        self.assertNotIn("register", nest.session_text(outside))
        self.assertTrue([n for n in board.notes(books) if "kept by plants" in n["text"]], "members told where it is")

        nest.check_pieces(books)                                      # first look: what was before isn't news
        nest.check_pieces(flow)
        plan = (books / "ROADMAP.md").read_text()
        (books / "ROADMAP.md").write_text(plan + "\n- [~] R90 Chase leads from the books (piece: leads, invoices) (related: R1)"
                                          "\n- [~] R91 Price list (piece: invoices)\n- [~] R92 Loyalty points (piece: loyalty)"
                                          "\n- [~] R93 Bill a job in parts (piece: billing)\n- [~] R94 Approve bills (piece: approvals)"
                                          "\n- [~] R95 Shared lists (piece: todo)\n")
        nest.check_pieces(books)
        told = [n["text"] for n in board.notes(books) if "R90" in n["text"] and "tagged with pieces" in n["text"]]
        self.assertEqual(len(told), 1, "the starter is told once")
        self.assertTrue(all(n.get("urgent") for n in board.notes(books) if "tagged with pieces" in n["text"]),
                        "it asks for a word before the build, so it goes in mid-turn")
        self.assertIn("flow owns Leads and the sales pipeline (`leads`)", told[0])
        self.assertNotIn("books owns", told[0], "its own piece is no news")
        heard = [n["text"] for n in board.notes(flow) if "books started R90" in n["text"]]
        self.assertEqual(len(heard), 1, "and the home project")
        self.assertTrue(all(n.get("low") for n in board.notes(flow) if "books started" in n["text"]))
        self.assertFalse([n for n in board.notes(books) if "R91" in n["text"] and "tagged" in n["text"]], "on its own piece")
        self.assertTrue([n for n in board.notes(books) if "R92" in n["text"] and "no decided home, for `loyalty`" in n["text"]
                         and "send plants one line" in n["text"]])
        self.assertTrue([n for n in board.notes(books) if "R93" in n["text"] and "split with flow" in n["text"]])
        self.assertEqual(len([n for n in board.notes(flow) if "books started R93" in n["text"]
                              and "splits with you" in n["text"]]), 1, "the other side of a split hears it")
        self.assertTrue([n for n in board.notes(books) if "R94" in n["text"] and "no decided home" in n["text"]],
                        "an undecided piece goes to the keeper first")
        self.assertFalse([n for n in board.notes(books) + board.notes(flow) if "R95" in n["text"]],
                         "a piece each keeps its own, naming no one, is no one's news")
        nest.check_pieces(books)
        self.assertEqual(len([n for n in board.notes(flow) if "books started R90" in n["text"]]), 1, "said once")

        work = nest.pieces("suite")
        self.assertEqual([it["id"] for _, it in work["leads"]], ["R90"])
        self.assertEqual(board.items(board.roadmap(books))["R90"]["text"], "Chase leads from the books")
        self.assertNotIn("Who owns what", board.nest_page(board.registry(), "suite"), "the map is a tab of its own")
        self.assertIn("href='/nest?n=suite&amp;view=map'>Map</a>", board.nest_page(board.registry(), "suite"))
        page = board.nest_page(board.registry(), "suite", "map")
        self.assertIn("<a class='on' href='/nest?n=suite&amp;view=map'>Map</a>", page)
        self.assertIn("Who owns what", page)
        self.assertIn("<span class='nmchip nmwarn' title='Leads and the sales pipeline'>", page,
                      "another member building on flow's piece shows amber")
        self.assertIn("<span class='nmchip' title='Amounts, prices, invoices'>", page, "its home's own work doesn't")
        self.assertIn("Tagged, with no row", page)
        self.assertIn("The work on each piece", page)
        self.assertEqual(board.nest_register_html("holodeck", []), "", "no register, no map")

    def test_nestmates_know_each_other_and_the_shared_vision_while_a_project_outside_sees_none(self):
        from colony import nest
        board.track(self.root)
        photonic, outside = self.project("photonic"), self.project("dnd")
        self.assertEqual(self.cli("nest", "holodeck").returncode, 0)                     # this project, by default
        self.assertIn("photonic is in the holodeck nest", self.cli("nest", "holodeck", "photonic").stdout)
        self.assertEqual(nest.nest_of(photonic), "holodeck")
        self.assertEqual([p.name for p in nest.nestmates(self.root)], ["photonic"])
        self.assertIsNone(nest.nest_of(outside))
        held = self.cli("nest", "garden")                    # the bare form never moves a project out of its nest
        self.assertEqual(held.returncode, 1)
        self.assertIn("colony nest garden plants", held.stdout)
        self.assertEqual(nest.nest_of(self.root), "holodeck")
        shared = Path(self.tmp.name) / "shared.md"
        shared.write_text("Walk into any story and live it.")
        r = self.cli("nest", "holodeck", "--vision", "--file", str(shared), "--words", "Yes, that's it.", "--context", "Agreed.")
        self.assertEqual(r.returncode, 0, r.stderr)
        look = self.cli("nest", "holodeck")                   # a nest's name alone is a look: its whole vision, nobody moved
        self.assertIn("Walk into any story and live it.", look.stdout)
        self.assertNotIn("isn't in it", look.stdout)
        out = subprocess.run([sys.executable, "-m", "colony", "nest", "holodeck"], cwd=outside, capture_output=True, text=True,
                             env=dict(os.environ, PYTHONPATH=str(Path(__file__).parents[1])))
        self.assertIn("colony nest holodeck dnd", out.stdout)
        self.assertIsNone(nest.nest_of(outside))
        for member in (self.root, photonic):                  # every member hears the change, before and after
            heard = [n["text"] for n in board.notes(member) if "shared vision" in n["text"] and "After:" in n["text"]]
            self.assertTrue(heard and "Walk into any story" in heard[-1])
        self.assertFalse([n for n in board.notes(outside) if "nest" in n["text"]])
        start = self.cli("notes", "--deliver", "--session").stdout
        self.assertIn("in the holodeck nest", start)
        self.assertIn("photonic", start)
        self.assertIn("Walk into any story", start)
        self.assertEqual(nest.nests()["holodeck"]["history"][-1]["words"], "Yes, that's it.")
        listing = self.cli("nest").stdout
        self.assertIn("holodeck: plants, photonic", listing)
        from colony import pins, showcase
        showcase.add(photonic, "A ballroom of people", "Forty generated guests.", link="https://example.com/ballroom")
        pins.add(self.root, "https://example.com/emitter", title="Emitter demo")
        showcase.add(outside, "Session zero map", "The campaign map.")
        # the nest's own page gathers its members' work, in tabs: on Backbone's, one after another under the map,
        # its 93 demos and 50 links made a long scroll on a phone (the person, at R247's try)
        tabbed = {v: board.nest_page(board.registry(), "holodeck", v) for v in ("", "links", "demos")}
        for v, shown in (("", "Walk into any story"), ("", ">photonic<"), ("", ">plants<"), ("demos", "A ballroom of people"),
                         ("links", "Emitter demo")):
            self.assertIn(shown, tabbed[v])
        self.assertNotIn("A ballroom of people", tabbed[""], "each on its own tab")
        self.assertIn("<div class='tabs'><a class='on' href='/nest?n=holodeck'>Overview</a><a class='' "
                      "href='/nest?n=holodeck&amp;view=links'>Links</a>", tabbed[""], "no Map tab without a register")
        self.assertNotIn("Session zero map", tabbed["demos"])
        self.assertIn("No nest named", board.nest_page(board.registry(), "nowhere"))
        side = board.sidebar(board.registry(), 0)        # the band shows each project alone; its list names their nests
        band, listing = side[:side.index("class='bandpop'")], side[side.index("class='bandpop'"):]
        self.assertNotIn("nestgroup", band, "no nest in the band, and nothing slides out")
        for name in ("photonic", "plants", "dnd"):
            self.assertRegex(band, r"<a class='proj[^>]*>.*?>" + name + "<", "each project a box of its own")
        self.assertRegex(listing, r"data-name='photonic' data-nest='holodeck'")
        self.assertRegex(listing, r"data-name='dnd' data-nest=''", "a project in no nest is listed in none")

    def test_a_nestmate_is_told_once_of_the_persons_answers_on_another_board_and_reads_them_with_one_command(self):
        from colony import nest
        board.track(self.root)
        mate, outside = self.project("photonic"), self.project("dnd")
        nest.join(self.root, "holodeck"); nest.join(mate, "holodeck")
        told = "the person gave"
        board.append(mate, "gates.jsonl", dict(type="gate", id="g-old", at="2026-01-05T10:00:00Z", question="Ship the emitter?"))
        board.append(mate, "gates.jsonl", dict(type="answer", of="g-old", at="2026-01-06T10:00:00Z", text="Ship it"))
        self.assertNotIn(told, self.cli("notes", "--deliver").stdout, "counting starts when it is first told of them")
        asked = board.add_gate(mate, "Keep the split of who holds the customer's yes?", item="R2")
        board.answer_gate(mate, asked["id"], "Yes, keep the split")
        moot = board.add_gate(mate, "Which colour for the deck?")
        board.withdraw_gate(mate, moot["id"], "the deck was dropped")
        board.add_note(mate, {"item": "R2"}, "Not yet, on R2: the dates are wrong R2 is back at [~] in your plan: it is "
                       "yours again, off their list until you say it's ready again with colony ready.",
                       author="person", kind="not-yet", words="the dates are wrong")
        board.add_note(mate, {"item": "R3"}, "The person approved R3: lovely, thanks Mark it done.", author="person")  # as before Nov 23
        board.add_note(mate, {"item": "R3"}, "Carry on with R3 when you can.", author="person")       # their note, no verdict
        board.add_note(mate, {"item": "R4"}, "Not yet, on R4: wrong colour When it's ready again, say so with colony "
                       "ready.", author="person")                                                    # as before Nov 18
        # a reply typed in a question's box that leaves it open (often their direction), and one its agent then recorded
        # as the answer in the same words, which shows once, as the answer
        join = board.add_gate(mate, "Who answers the join question?", item="R5")
        board.add_note(mate, {"gate": join["id"], "item": "R5", "asked": "Send it to the other project to answer"},
                       f"The person replied on \"{join['question']}\" (still open): Send it to the other project to answer\n"
                       f"If this answers it, record it: colony gate --answered {join['id']} ...", author="person")
        same = board.add_gate(mate, "Keep the deck dark?")
        board.add_note(mate, {"gate": same["id"], "item": None, "asked": "Dark, yes"},
                       f"The person replied on \"{same['question']}\" (still open): Dark, yes\nIf this answers it, ...",
                       author="person")
        board.answer_gate(mate, same["id"], "Dark, yes")
        # what they said shows whole however long, and on a question with points their comment comes before the
        # points' wording, which alone is cut (Nov 23: a cut at 500 characters left out all of their own words)
        long = "Keep the split, and here is why. " + "The customer says yes once, to one of us. " * 20 + "That is all."
        wide = board.add_gate(mate, "How do we share the customer's yes?")
        board.answer_gate(mate, wide["id"], long)
        board.append(mate, "gates.jsonl", dict(type="gate", id="g-points", at=board.now(), question="Take the points?",
                     points=[dict(id="P1", text="Price the included work at zero. " * 20), dict(id="P2", text="Drop the second visit")]))
        board.answer_gate(mate, "g-points", "Only where the customer sees it", decisions={"P1": "accept", "P2": "reject"})
        turn = self.cli("notes", "--deliver").stdout
        self.assertIn("the person gave 8 answers on your nestmates' boards (photonic 8)", turn)
        self.assertIn("colony nest --answers", turn)
        self.assertNotIn(told, self.cli("notes", "--deliver").stdout, "told once, not at every turn")
        self.assertIn(told, self.cli("notes", "--deliver", "--session").stdout, "and at a session start while unread")
        back = self.cli("nest", "--answers", "--since", "2026-01-01").stdout
        self.assertIn("Ship it", back)
        self.assertIn(told, self.cli("notes", "--deliver", "--session").stdout, "looking back from a day marks nothing read")
        listed = self.cli("nest", "--answers").stdout
        for shown in ("photonic (8)", "asked \"How do we share the customer's yes?\": " + long.strip(),
                      "asked \"Take the points?\": Only where the customer sees it [on its points: accept P1 (Price the "
                      "included work at zero. Price", "…); reject P2 (Drop the second visit)]", "asked \"Keep the split of who holds the customer's yes?\" (R2): Yes, keep the split",
                      "not yet on R2: the dates are wrong", "approved R3: lovely, thanks", "not yet on R4: wrong colour",
                      "replied on \"Who answers the join question?\" (R5) (still open): Send it to the other project to answer",
                      "asked \"Keep the deck dark?\": Dark, yes"):
            self.assertIn(shown, listed)
        self.assertNotIn("replied on \"Keep the deck dark?\"", listed)
        for left_out in ("Which colour", "Ship it", "Carry on with R3"):
            self.assertNotIn(left_out, listed)
        self.assertNotIn(told, self.cli("notes", "--deliver", "--session").stdout, "read: the count starts again")
        self.assertIn("answered nothing", self.cli("nest", "--answers").stdout)
        self.assertEqual(nest.answers_line(outside, session=True), ("", None), "a project in no nest hears nothing")
        self.assertEqual(nest.answers(outside, ""), [])

    def test_a_project_is_in_one_nest_and_keeps_it_when_closed_and_reopened(self):
        from colony import nest
        board.track(self.root)
        nest.join(self.root, "holodeck")
        nest.join(self.root, "family")
        self.assertEqual(nest.nest_of(self.root), "family")
        self.assertNotIn("holodeck", nest.nests())                     # an empty nest with no vision is gone
        board.remove_project(self.root)
        board.track(self.root)
        self.assertEqual(nest.nest_of(self.root), "family")
        self.assertIn("left the family nest", self.cli("nest", "--leave").stdout)
        self.assertIsNone(nest.nest_of(self.root))
        self.assertIn("No nests yet", self.cli("nest").stdout)
        self.assertNotEqual(self.cli("nest", "nowhere", "--vision", "--file", "x").returncode, 0)

    def test_a_nest_keeps_its_standards_in_the_persons_words_and_a_newer_one_replaces_an_older(self):
        from colony import nest
        board.track(self.root)
        nest.join(self.root, "holodeck")
        self.assertEqual(self.cli("nest", "holodeck", "--standard", "no break-fixing", "--from", "holo-emitter").returncode, 0)
        self.cli("nest", "holodeck", "--standard", "generation needs no human sign-off", "--from", "holo-emitter")
        self.cli("nest", "holodeck", "--standard", "fixes go to the workflow, never one asset", "--replaces", "1")
        listing = self.cli("nest").stdout
        self.assertNotIn("no break-fixing", listing)
        self.assertIn('standard 2: "fixes go to the workflow, never one asset"', listing)
        self.assertIn("said in holo-emitter", listing)
        self.assertIn("generation needs no human sign-off", board.nest_page(board.registry(), "holodeck"))
        self.assertFalse([n for n in board.notes(self.root) if "sign-off" in n["text"]])   # held, not pushed into context
        nest.leave(self.root)
        self.assertIn("holodeck", nest.nests())                  # its standards keep it, with no projects left
        nest.join(self.root, "holodeck")
        self.cli("nest", "holodeck", "--drop", "1")
        self.assertEqual([r["words"] for r in nest.nests()["holodeck"]["standards"]], ["fixes go to the workflow, never one asset"])
        self.assertNotEqual(self.cli("nest", "holodeck", "--drop", "5").returncode, 0)


class PageTest(BoardBase):
    def test_the_vision_starts_folded_to_its_first_sentence_and_flows_without_the_files_line_breaks(self):
        board.track(self.root)
        text = ("**holo-emitter: walk into any place, and it's there.** The north star is the\nholodeck, on a phone first.\n\n"
                "Three projects make it:\n- construct is the narrator, built on the\n  roots of storytelling\n- pattern-buffer holds the world")
        vision.save(self.root, text, how='conversation', words='Yes.', context='Agreed.')
        box = board.vision_box(self.root, 0)
        self.assertTrue(box.startswith("<details class='vision'><summary><b>Vision</b> · holo-emitter: walk into any place, and it&#x27;s there.</summary>"))
        self.assertIn("<p><strong>holo-emitter: walk into any place, and it&#x27;s there.</strong> The north star is the holodeck, on a phone first.</p>", box)
        self.assertIn("<li>construct is the narrator, built on the roots of storytelling</li><li>pattern-buffer holds the world</li>", box)

    def test_the_status_leads_a_projects_page_and_the_last_project_to_start_working_comes_first(self):
        board.track(self.root)
        other = Path(self.tmp.name) / "photonic"
        other.mkdir()
        (other / "ROADMAP.md").write_text(ROADMAP)
        board.track(other)
        page = board.render(board.registry(), 0)
        self.assertLess(page.index("class='status'"), page.index("class='vision'"))
        names = lambda: re.findall(r"<span class='project-label'[^>]*>([\w-]+)</span>", board.sidebar(board.registry(), 0))
        board.woke(other)
        self.assertEqual(names()[0], "photonic")
        board.woke(self.root)
        self.assertEqual(names()[0], "plants")
        # an open page hears the order with each poll, and moves its chips to it
        plist = board.projects()
        self.assertEqual(board.nav_order(plist)[0], ["p", plist.index(self.root)])
        board.save_json(board.home() / "woke.json", {str(other.resolve()): "2099-01-01T00:00:00Z"})
        self.assertEqual(board.nav_order(plist)[0], ["p", plist.index(other)])
        self.assertIn("reorder(st.nav)", board.POLL)


class ArchiveAndListTest(BoardBase):
    def test_an_archived_project_at_rest_goes_at_once_and_hears_why_when_it_comes_back(self):
        board.track(self.root)
        self.assertEqual(board.close_project(self.root, why="Done for now", archive=True), "closed", "asked for nothing")
        self.assertEqual(board.projects(), [])
        self.assertFalse(console.live(self.root))
        self.assertIn("“Done for now”", board.archived_shelf())
        self.assertEqual(board.bring_back([self.root]), ["plants"])
        back = [n for n in board.notes(self.root) if "is open again" in n["text"]]
        self.assertEqual(len(back), 1)
        self.assertIn("Done for now", back[0]["text"])
        board.track(self.root)
        self.assertEqual(len([n for n in board.notes(self.root) if "is open again" in n["text"]]), 1)   # said once

    def test_one_at_work_lands_that_turn_first_and_archiving_one_already_closing_asks_nothing_more(self):
        board.track(self.root)
        console.ensure(self.root)
        working = dict(console.snapshot(self.root), state="working")
        with patch("colony.console.snapshot", return_value=working):
            self.assertEqual(board.close_project(self.root, why="Parked", archive=True), "closing")
            note = [n for n in board.notes(self.root) if n.get("kind") == "close"][-1]
            self.assertIn("The person is archiving this project.", note["text"])
            self.assertIn("Archived shelf", note["text"])
            self.assertNotIn("ARCHIVE.md", note["text"])
            other = self.photonic()
            console.ensure(other)
            self.assertEqual(board.close_project(other), "closing")
            board.close_project(other, archive=True)
        self.assertEqual(len([n for n in board.notes(other) if n.get("kind") == "close"]), 1, "the close it has does")
        board.finish_closing(other)
        self.assertIn("photonic", board.archived_shelf())

    def test_a_project_taken_off_before_the_shelf_is_on_it_too(self):
        board.track(self.root)
        board.close_project(self.root)                               # closed, not archived: off the board all the same
        self.assertIn("<b>plants</b>", board.archived_shelf())
        board.bring_back([self.root])
        self.assertEqual([p.name for p in board.projects()], ["plants"])

    def photonic(self):
        other = Path(self.tmp.name) / "photonic"
        other.mkdir()
        (other / "ROADMAP.md").write_text(ROADMAP)
        board.track(other)
        return other

    def test_an_archived_group_offers_each_project_separately_and_labels_group_restore(self):
        from colony import nest
        board.track(self.root)
        roots = [self.root]
        for i in range(6):
            root = Path(self.tmp.name) / f'project-{i}'
            root.mkdir()
            (root / 'ROADMAP.md').write_text(ROADMAP)
            board.track(root)
            roots.append(root)
        for root in roots:
            nest.join(root, 'holodeck')
        board.archive_together(roots)
        for page in (board.archived_shelf(), board.nest_page(board.registry(), 'holodeck')):
            forms = re.findall(r"<form[^>]*action='/bring-back'[^>]*>.*?</form>", page, re.S)
            chosen = [f for f in forms if f"name='path' value='{self.root}'" in f]
            self.assertEqual(len(chosen), 1, 'a single project must have its own restore control')
            self.assertIn('Bring back plants', chosen[0])
            self.assertTrue(any("name='nest'" in f and '>Bring back group<' in f for f in forms))
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            urllib.request.urlopen(urllib.request.Request(f'http://127.0.0.1:{httpd.server_address[1]}/bring-back',
                                                          data=urllib.parse.urlencode({'path': str(self.root)}).encode())).close()
        finally:
            httpd.shutdown()
            httpd.server_close()
        self.assertEqual(board.projects(), [self.root])
        self.assertEqual(set(board.archived_off()), {str(r) for r in roots[1:]})

    def test_a_group_is_archived_together_and_comes_back_together_from_the_shelf(self):
        from colony import nest
        board.track(self.root)
        other = self.photonic()
        nest.join(self.root, "holodeck")
        nest.join(other, "holodeck")
        self.assertEqual(set(board.archive_together([self.root, other], why="Back after the launch").values()), {"closed"})
        reg = board.registry()
        self.assertEqual(board.projects(reg), [])
        shelf = board.archived_shelf()
        self.assertIn("<b>holodeck</b> <span class='muted'>group · 2 projects", shelf)
        self.assertIn("“Back after the launch”", shelf)
        self.assertIn("Archived: holodeck (2) →", board.archived_shelf(link=True))
        home = board.home_page(reg)
        self.assertIn("id='archived' data-k='archived'><summary>Archived · 2</summary>", home, "on the front page, folded to a line")
        self.assertIn("<b>holodeck</b>", home.split("id='archived'")[1])
        self.assertIn("action='/bring-back'", board.nest_page(reg, "holodeck"), "and on the group's own page")
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{httpd.server_address[1]}/bring-back",
                                                          data=b"nest=holodeck"))
        finally:
            httpd.shutdown()
        self.assertEqual({p.name for p in board.projects()}, {"plants", "photonic"}, "the group's row brings all of it back")
        self.assertEqual(nest.nest_of(other), "holodeck")
        self.assertEqual(board.archived_shelf(), "")
        self.assertEqual(len([n for n in board.notes(other) if "is open again" in n["text"]]), 1)

    def test_a_shared_projects_seats_are_archived_and_brought_back_with_each_other(self):
        board.track(self.root)
        other = self.photonic()
        seats = dict(id="x", canonical=str(self.root.resolve()), members=[str(self.root.resolve()), str(other.resolve())],
                     lead=str(self.root.resolve()), generation=1, owners={}, assignments={}, checkpoints=[], goals={}, paused=False)
        with patch("colony.lead.group", return_value=seats):
            with self.assertRaises(ValueError):
                board.close_project(self.root, archive=True)          # one seat alone: still refused
            self.assertEqual(set(board.archive_together([self.root])), {"plants", "photonic"})
            self.assertEqual(board.bring_back([other]), ["photonic", "plants"])
        self.assertEqual({p.name for p in board.projects()}, {"plants", "photonic"})

    def test_a_project_can_join_or_leave_a_nest_from_its_page(self):
        from colony import nest
        board.track(self.root)
        other = Path(self.tmp.name) / "photonic"
        other.mkdir()
        (other / "ROADMAP.md").write_text(ROADMAP)
        board.track(other)
        self.assertIn("Start a new nest", board.nest_form(0, self.root))
        nest.join(other, "holodeck")
        self.assertIn("name='name' value='holodeck'>holodeck <span class='muted'>1</span></button>", board.nest_form(0, self.root),
                      "the nests there are, listed to join with a tap")
        self.assertIn("Take it out", board.nest_form(1, other))
        self.assertNotIn("href='/projects'", board.sidebar(board.registry(), 0), "All projects is the front page now")

    def test_a_nests_page_is_a_tap_from_its_chip_and_adds_or_takes_out_its_projects(self):
        import threading, urllib.request
        from http.server import ThreadingHTTPServer
        from colony import nest
        board.track(self.root)
        other = Path(self.tmp.name) / "photonic"
        other.mkdir()
        (other / "ROADMAP.md").write_text(ROADMAP)
        board.track(other)
        nest.join(other, "holodeck")
        kiln = Path(self.tmp.name) / "kiln"                # a nest of one shows its project alone: a second, for its chip
        kiln.mkdir()
        board.track(kiln)
        nest.join(kiln, "holodeck")
        reg = board.registry()
        mine = [i for i, p in enumerate(board.projects(reg)) if p.name == "photonic"][0]
        self.assertIn("data-nest='holodeck'", board.sidebar(reg, mine), "the list sorts by it, its heading a tap to its page")
        self.assertIn("h.href = '/nest?n=' + encodeURIComponent(last)", board.CHIPS)
        nest.leave(kiln)
        page = board.nest_page(reg, "holodeck")
        self.assertIn("Add or take out projects", page)
        self.assertIn(f"<option value='{1 - mine}'>plants</option>", page, "a project outside it, to add")
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            post = lambda path, data: urllib.request.urlopen(urllib.request.Request(
                f"http://127.0.0.1:{httpd.server_address[1]}{path}", data=data.encode()))
            r = post("/nest/join", f"p={1 - mine}&name=holodeck&back=/nest?n=holodeck")
            self.assertTrue(r.url.endswith("/nest?n=holodeck"), "back on the nest's page")
            self.assertEqual(nest.nest_of(self.root), "holodeck")
            post("/nest/leave", f"p={1 - mine}&back=/nest?n=holodeck")
            r = post("/nest/leave", f"p={mine}&back=/nest?n=holodeck")
            self.assertNotIn("/nest", r.url, "its last project out, the nest is gone: not its page")
            self.assertIsNone(nest.nest_of(other))
        finally:
            httpd.shutdown()


class NestOrderTest(BoardBase):
    def test_the_person_can_put_the_groups_in_their_own_order_and_projects_within_keep_to_activity(self):
        from colony import nest
        board.track(self.root)
        names = []
        for n in ("photonic", "dnd", "shop"):
            d = Path(self.tmp.name) / n
            d.mkdir()
            (d / "ROADMAP.md").write_text(ROADMAP)
            board.track(d)
            names.append(d)
        nest.join(names[0], "holodeck")
        nest.join(names[1], "games")
        board.woke(names[0])
        groups = lambda: list(dict.fromkeys(here for _, _, here in board.arranged(board.projects())))
        self.assertEqual(groups()[0], "holodeck", "by activity, until the person orders them")
        port = None
        from http.server import ThreadingHTTPServer
        server = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        host = f"127.0.0.1:{server.server_address[1]}"
        req = urllib.request.Request(f"http://{host}/nests/order", data=b"n=games&n=&n=holodeck",
                                     headers={"Host": host, "Origin": f"http://{host}"})
        self.assertEqual(urllib.request.urlopen(req).status, 204)
        self.assertEqual(groups(), ["games", "", "holodeck"])
        board.woke(names[0])
        self.assertEqual(groups(), ["games", "", "holodeck"], "theirs stays, whatever wakes")


class PinTest(BoardBase):
    def test_pinned_projects_lead_every_list_and_each_group_sorts_by_its_latest_stir(self):
        from colony import nest
        board.track(self.root)
        dirs = []
        for n in ("photonic", "dnd", "shop"):
            d = Path(self.tmp.name) / n
            d.mkdir()
            (d / "ROADMAP.md").write_text(ROADMAP)
            board.track(d)
            dirs.append(d)
        nest.join(dirs[0], "holodeck")
        nest.join(dirs[1], "holodeck")
        from http.server import ThreadingHTTPServer
        server = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        host = f"127.0.0.1:{server.server_address[1]}"
        idx = {p.resolve(): i for i, p in enumerate(board.projects())}
        pin = lambda d, on: urllib.request.urlopen(urllib.request.Request(
            f"http://{host}/project/pin", data=f"p={idx[d.resolve()]}&on={on}".encode(),
            headers={"Host": host, "Origin": f"http://{host}"})).status
        self.assertEqual(pin(dirs[2], 1), 204)
        self.assertEqual(pin(self.root, 1), 204)
        rows = board.arranged(board.projects())
        self.assertEqual([here for _, _, here in rows][:2], [board.PINNED] * 2, "the pinned come first")
        self.assertEqual({p.resolve() for _, p, h in rows if h == board.PINNED}, {dirs[2].resolve(), self.root.resolve()})
        # within the pinned, the one that last stirred leads: idle to working, or a roadmap item taken up
        board.woke(self.root)
        time.sleep(1.1)
        board.woke(dirs[2])
        self.assertEqual(board.arranged(board.projects())[0][1].resolve(), dirs[2].resolve())
        items = json.loads((board.home() / "items.json").read_text()) if (board.home() / "items.json").exists() else {}
        items[str(self.root.resolve())] = {"R9": {"state": "doing", "started": time.time() + 5, "at": time.time() + 5}}
        board.save_json(board.home() / "items.json", items)
        self.assertEqual(board.arranged(board.projects())[0][1].resolve(), self.root.resolve(), "an item taken up counts")
        page = board.home_page(board.registry())
        self.assertIn("pinbtn on", page)
        self.assertNotIn("data-nest='\x01", page)
        self.assertEqual(pin(dirs[2], 0), 204)
        self.assertNotIn(dirs[2].resolve(), {p.resolve() for _, p, h in board.arranged(board.projects()) if h == board.PINNED})

    def test_the_top_menu_follows_activity_alone_whatever_order_the_person_dragged(self):
        from colony import nest
        board.track(self.root)
        dirs = []
        for n in ("photonic", "dnd"):
            d = Path(self.tmp.name) / n
            d.mkdir()
            (d / "ROADMAP.md").write_text(ROADMAP)
            board.track(d)
            dirs.append(d)
        nest.join(dirs[0], "holodeck")
        nest.join(dirs[1], "holodeck")
        reg = board.registry()
        reg["settings"]["nest_order"] = ["", "holodeck"]
        board.save_registry(reg)
        board.woke(dirs[0])
        time.sleep(1.1)
        board.woke(dirs[1])
        menu = [(p.name, h) for _, p, h in board.arranged(board.projects(), theirs=False)]
        self.assertEqual(menu[:2], [("dnd", "holodeck"), ("photonic", "holodeck")], "the nest comes forward, led by what moved it")
        self.assertEqual([h for _, _, h in board.arranged(board.projects())][0], "", "the board's list keeps their order")
        nav = board.sidebar(board.registry(), -1)
        band = nav[nav.index("class='navrow'"):nav.index("class='bandpop'")]
        self.assertNotIn("nav:holodeck", band, "the band shows no nests (R135)")
        self.assertLess(band.index(">dnd<"), band.index(">photonic<"))
        self.assertLess(band.index(">photonic<"), band.index(f">{self.root.name}<"), "each by its own activity, whatever was dragged")

    def test_a_project_page_says_whether_it_is_pinned_beside_message_and_a_tap_changes_it(self):
        board.track(self.root)
        page = board.render(board.registry(), 0)
        title = page.split("<div class='titlerow'>")[1].split("</div>")[0]
        self.assertIn("pinProject(event, 0, 1)'>", title)
        self.assertLess(title.index("class='ppin"), title.index("Message"))
        reg = board.registry()
        reg["settings"]["pinned_projects"] = [str(self.root.resolve())]
        board.save_registry(reg)
        title = board.render(board.registry(), 0).split("<div class='titlerow'>")[1].split("</div>")[0]
        self.assertIn("pinProject(event, 0, 0)'>", title)
        self.assertIn("Unpin</a>", title)


class WeakenedTest(BoardBase):
    def test_a_commit_that_weakens_its_tests_without_saying_why_is_put_to_the_agent_once(self):
        from colony import weakened
        test = self.root / "tests" / "test_pots.py"
        test.parent.mkdir()
        test.write_text("import pytest\n\ndef test_size():\n    assert size(1) == 2\n    assert size(2) == 4\n\n"
                        "def test_glaze():\n    assert glaze() == 'blue'\n")
        (self.root / "tests" / "test_old.py").write_text("def test_old():\n    assert True\n")
        self.commit("tests for pots")
        weakened.check(self.root)
        self.assertEqual(board.notes(self.root), [], "the first look tells nothing: what came before isn't news")
        test.write_text(test.read_text().replace("    assert size(2) == 4\n", ""))
        self.commit("Pots size right")                                   # an assertion out, not a word on it
        test.write_text(test.read_text().replace("def test_glaze", "@pytest.mark.skip\ndef test_glaze"))
        self.commit("Glaze done")
        test.write_text(test.read_text() + "\ndef test_more():\n    assert size(3) == 6\n")
        self.commit("More sizes")                                       # tests only added: nothing
        test.write_text(test.read_text().replace("    assert size(3) == 6\n", "    assert size(3) in (6, 7)\n"))
        self.commit("Sizes may round")                                  # a rewrite in place: one out, one in
        (self.root / "tests" / "test_old.py").unlink()
        self.commit("Drop the old tests: the old pots are gone")       # it says why
        weakened.check(self.root)
        weakened.check(self.root)
        told = [n["text"] for n in board.notes(self.root)]
        self.assertEqual(len(told), 2, told)
        self.assertIn("(Pots size right) weakened its tests and its message gives no reason: 1 assertion taken out.", told[0])
        self.assertIn("(Glaze done) weakened its tests and its message gives no reason: 1 skip put in.", told[1])
        self.assertIn("say why with colony noted", told[1])
        board.track(self.root)
        self.assertIn("(Glaze done) weakened its tests", board.render(board.registry(), 0, "roadmap"),
                      "the person sees it beside the project until the agent answers")
        self.assertIn("weakened.check(p)", Path(monitor.__file__).read_text(), "the monitor reads each project's commits")
        self.assertEqual(weakened.weakened(self.root, self.git("rev-parse", "HEAD").strip()), ["deleted tests/test_old.py"])
        (self.root / "tests" / "test_new.py").write_text("def test_n():\n    assert 1\n")
        test.unlink()
        self.commit("Tests moved")
        self.assertIn("deleted tests/test_pots.py", weakened.weakened(self.root, "HEAD"))
        spec = self.root / "design" / "specs" / "25-pots.md"
        spec.parent.mkdir(parents=True)
        spec.write_text("# Pots\n- assert each size\n")
        self.commit("A spec for pots")
        spec.unlink()
        self.commit("Pots closed")
        self.assertEqual(weakened.weakened(self.root, "HEAD"), [], "a design spec taken out is not a test")

    def test_a_commit_put_to_one_seat_is_not_put_again_where_it_is_merged_in(self):
        from colony import weakened
        test = self.root / "tests" / "test_pots.py"
        test.parent.mkdir()
        test.write_text("def test_size():\n    assert size(1) == 2\n    assert size(2) == 4\n")
        (self.root / ".gitignore").write_text(".board/\n")             # each seat keeps its own board, as real ones do
        self.git("rm", "-r", "-q", "--cached", "--ignore-unmatch", ".board")
        self.commit("tests for pots")
        seat = self.root.parent / "plants-codex"
        subprocess.run(["git", "clone", "-q", str(self.root), str(seat)], check=True)
        (seat / ".board").mkdir(exist_ok=True)
        weakened.check(self.root); weakened.check(seat)
        test.write_text(test.read_text().replace("    assert size(2) == 4\n", ""))
        self.commit("Pots size right")
        weakened.check(self.root)
        self.assertEqual(len(board.notes(self.root)), 1)
        subprocess.run(["git", "-C", str(seat), "fetch", "-q", "origin"], check=True)
        subprocess.run(["git", "-C", str(seat), "merge", "-q", "--ff-only", "FETCH_HEAD"], check=True)
        weakened.check(seat)
        self.assertEqual(board.notes(seat), [], "the lead's seat had it; the helper that merged it in isn't told again")
