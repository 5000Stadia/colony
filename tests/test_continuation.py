"""Goal lifecycle checks with a local RPC double and isolated board records."""
from copy import deepcopy
import json
import subprocess
import sys
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from colony import board, console, context, continuation, lead, progress, providers
from colony import codex_remote, hours, monitor, recovery, vision
from colony.codex_rpc import RPCError
from colony.codex_transfer import atomic_json


class Goals:
    """No native process, account, network or model request is made."""
    def __init__(self):
        self.goals = {}
        self.calls = []
        self.before_get = None
        self.before_set = None
        self.lost = False
        self.reject = False
        self.result_status = None
        self.sequence = 0
        self.threads = {}

    def call(self, method, params):
        self.calls.append((method, deepcopy(params)))
        if method == 'thread/loaded/list':
            return dict(data=list(self.threads))
        tid = params['threadId']
        if method == 'thread/read':
            return dict(thread=dict(status=dict(type=self.threads[tid])))
        if method == 'thread/goal/get':
            if self.before_get:
                self.before_get(self, tid)
            return dict(goal=deepcopy(self.goals.get(tid)))
        if method == 'thread/goal/clear':
            if self.before_set:
                self.before_set(self, tid, params)
            if self.reject:
                raise RPCError('Native clear rejected the operation')
            self.goals.pop(tid, None)
            if self.lost:
                self.lost = False
                raise RPCError('Lost clear response; operation not retried')
            return {}
        if method != 'thread/goal/set':
            raise AssertionError('Unexpected RPC: ' + method)
        if self.before_set:
            self.before_set(self, tid, params)
        if self.reject:
            raise RPCError('Native setter rejected the operation')
        previous = self.goals.get(tid)
        self.sequence += 1
        value = dict(objective=params.get('objective', previous['objective'] if previous else None),
                     status=self.result_status or params.get('status', 'paused'),
                     createdAt=previous['createdAt'] if previous else self.sequence)
        self.goals[tid] = value
        if self.lost:
            self.lost = False
            raise RPCError('Lost response; operation not retried')
        return dict(goal=deepcopy(value))

    def setters(self):
        return [params for method, params in self.calls if method == 'thread/goal/set']

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


class ContinuationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='colony-continuation-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root, self.helper = [self.base / name for name in ('lead', 'helper')]
        for root in (self.root, self.helper):
            (root / '.board').mkdir(parents=True)
            (root / '.board' / 'settings.json').write_text(json.dumps(dict(provider='codex')))
            (root / 'ROADMAP.md').write_text('# Test\n\n## Vision\n\nA useful completed version.\n\n'
                                          '## M1 — Version\n\n- [~] R1 First\n- [ ] R2 Second\n')
        self.env = patch.dict(os.environ, COLONY_BOARD_HOME=str(self.base / 'board'),
                              COLONY_PROJECT=str(self.root), COLONY_CONSOLE=console.session_name(self.root))
        self.env.start()
        self.addCleanup(self.env.stop)
        board.save_registry(dict(roots=[str(self.root), str(self.helper)], settings=dict(provider='codex', messaging=False)))
        self.checkpoint = dict(id='M1', milestone='M1', outcome='A usable version', definition='Both items work',
                               items=['R1', 'R2'], state='active', run=1)
        lead.update(self.root, lambda g: g.update(members=[str(self.root), str(self.helper)],
                    checkpoints=[deepcopy(self.checkpoint)], active_checkpoint='M1'))
        self.client = Goals()
        self.socket = self.base / 'rpc.sock'
        self.socket.touch()
        self.tid = 'lead-thread'
        for root, tid in ((self.root, self.tid), (self.helper, 'helper-thread')):
            atomic_json(context.file(root, 'context-session.json'), dict(provider='codex', id=tid, path=str(root / 'rollout.jsonl')))
        self.patches = [patch.object(continuation, 'safe_arm', return_value=True),
                        patch('colony.codex_rpc.Client', return_value=self.client),
                        patch('colony.codex_remote.socket_for', return_value=self.socket)]
        for mocked in self.patches:
            mocked.start()
            self.addCleanup(mocked.stop)
        continuation._last.clear()

    def objective(self, root=None):
        root = root or self.root
        return progress.objective(root, root)

    def own(self, state='active', *, root=None, tid=None, objective=None, **receipt):
        root, tid = root or self.root, tid or self.tid
        goal = dict(objective=objective or self.objective(root), status=state, createdAt=17)
        self.client.goals[tid] = goal
        value = dict(thread=tid, objective=goal['objective'], native_created=17, last_status=state,
                     outcome='confirmed', scope=continuation.scope(lead.info(root), root), **receipt)
        continuation.save(root, value, lead.info(root)['generation'])
        return goal

    def reconcile(self, root=None, tid=None, **kw):
        root, tid = root or self.root, tid or self.tid
        atomic_json(context.file(root, 'context-session.json'), dict(provider='codex', id=tid, path=str(root / 'rollout.jsonl')))
        return continuation.reconcile(root, self.client, tid, **kw)

    def assigned(self):
        value = dict(item='R1', owner=str(self.helper), state='working', workspace=str(self.helper),
                     generation=0, base='', branch=None)
        lead.update(self.root, lambda g: g.update(owners={'R1': str(self.helper)}, assignments={'R1': value}))
        return value

    def test_creates_once_reuses_and_persists_intent_before_setter(self):
        intents = []
        def persisted(client, tid, params):
            receipt = continuation.status(self.root)
            self.assertEqual(receipt['pending'], {k: v for k, v in params.items() if k != 'threadId'})
            self.assertEqual(receipt['pending_thread'], tid)
            self.assertEqual(receipt['outcome'], 'unknown')
            intents.append(receipt)
        self.client.before_set = persisted
        first = self.reconcile()
        second = self.reconcile()
        self.assertEqual(len(self.client.setters()), 1)
        self.assertEqual(first['native_created'], second['native_created'])
        self.assertEqual(first['objective'], self.objective())
        self.assertNotIn('pending', second)
        self.assertEqual(len(intents), 1)

    def test_restore_shows_the_native_pause_and_current_checkpoint_without_resuming_it(self):
        import io
        from contextlib import redirect_stdout
        from colony import cli
        goal = self.own(state='paused', paused_by='context refresh')
        payload = dict(session_id=self.tid, transcript_path=str(self.root / 'rollout.jsonl'),
                       cwd=str(self.root), hook_event_name='SessionStart', source='compact')
        def briefing():
            with patch.object(cli, '_hook_input', return_value=payload), patch.object(context, 'in_project', return_value=True), \
                    patch.object(codex_remote, 'accepts_hook', return_value=True), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli.main(['notes', '--deliver', '--session', '--console', 'codex']), 0)
            return out.getvalue()
        line = briefing()
        self.assertIn('checkpoint M1 is active', line)
        self.assertIn('native goal is paused', line)
        self.assertIn('paused it for a context refresh', line)
        self.assertIn('Wait for the goal to resume', line)
        # A native compaction can return inside the very turn that must finish before rearming.
        for automatic in (True, False):
            job = dict(session=self.tid, automatic=automatic, mid_turn=True, phase='emitted')
            atomic_json(context.file(self.root), dict(job=job))
            line = briefing()
            self.assertIn('Continue the approved work already underway in this turn', line)
            self.assertNotIn('Wait for the goal to resume', line)
        payload['source'] = 'resume'
        self.assertIn('Wait for the goal to resume', briefing())
        progress.pause(self.root, True, by=self.root, why='Waiting for the release test')
        self.assertIn('Waiting for the release test', continuation.session_line(self.root, self.tid))
        goal.update(createdAt=23, objective='A personal objective')
        self.assertNotIn('Colony paused it', continuation.session_line(self.root, self.tid))
        self.assertEqual(continuation.session_line(self.root, 'old-session'), '')
        self.assertEqual(self.client.setters(), [])

    def test_refresh_guidance_respects_other_holds_and_goal_ownership(self):
        goal = self.own('paused', paused_by='context refresh')
        def line():
            return continuation.session_line(self.root, self.tid, mid_turn=True)
        with patch.object(context, 'refreshing', return_value=True):
            self.assertEqual(progress.hold(self.root, self.root), 'context refresh')
            self.assertIn('Continue the approved work', line())
            for target, value in [('colony.usage.paused', {str(self.root): {}}), ('colony.board.paused', True),
                                  ('colony.board.asks', ['open']), ('colony.board.fenced', True)]:
                with self.subTest(target=target), patch(target, return_value=value):
                    self.assertIn('Wait for the goal to resume', line())
            goal.update(createdAt=42)
            self.assertIn('Wait for the goal to resume', line())
            goal.update(createdAt=17)
            lead.update(self.root, lambda g: g['checkpoints'][0].update(state='review'))
            self.assertIn('Wait for the goal to resume', line())
        self.assertEqual(self.client.setters(), [])

    def test_colonys_own_pause_for_a_review_does_not_say_wait_while_the_next_version_may_start(self):
        # Dec 16 (dev report): told to wait for the goal to resume, while the idle wake offered work beside the review
        self.own(state='paused', paused_by='version waiting for human review')
        def review(g):
            next(c for c in g['checkpoints'] if c['id'] == 'M1')['state'] = 'review'
        lead.update(self.root, review)
        line = continuation.session_line(self.root, self.tid)
        self.assertIn('checkpoint M1 is review', line)
        self.assertIn('Colony paused it while the version waits on the person', line)
        self.assertIn('colony progress --start ID', line)
        self.assertNotIn('Wait for the goal to resume', line)
        progress.pause(self.root, True, by=self.root, why='Waiting for the release test')     # a pause still says wait
        self.assertIn('Wait for the goal to resume', continuation.session_line(self.root, self.tid))

    def test_does_not_adopt_foreign_goal_even_with_matching_objective(self):
        for objective in ('A different personal goal', self.objective()):
            with self.subTest(objective=objective):
                self.client.goals[self.tid] = dict(objective=objective, status='active', createdAt=41)
                result = self.reconcile()
                self.assertTrue(result['foreign'])
                self.assertFalse(result['native_stopped'])
                self.assertIn('person', result['error'])
                self.assertEqual(self.client.setters(), [])

    def test_a_finished_goal_its_agent_set_in_colonys_words_gives_way_to_the_next_version(self):
        # Nov 25, a project's report: its agent set colony's goal itself, so the next version found it foreign
        lead.update(self.root, lambda g: g.update(members=[str(self.root)]))
        first = self.objective()
        self.client.goals[self.tid] = dict(objective=first, status='complete', createdAt=41)
        result = self.reconcile()
        self.assertNotIn('foreign', result)
        self.assertEqual(result['hold'], 'native goal completed; present integration and review evidence',
                         'its own version, finished: it waits for review, nothing restarted')
        self.assertEqual(self.client.setters(), [])
        def nxt(g):
            g['checkpoints'][0]['state'] = 'accepted'
            g['checkpoints'].append(dict(id='M2', milestone='M2', outcome='Next', definition='R2 works', items=['R2'],
                                         state='active', run=1))
            g['active_checkpoint'] = 'M2'
        lead.update(self.root, nxt)
        plan = self.root / 'ROADMAP.md'
        plan.write_text(plan.read_text().replace('- [~] R1', '- [x] R1'))
        self.reconcile()
        [setter] = self.client.setters()
        self.assertEqual((setter['objective'], setter['status']), (self.objective(), 'active'), 'the next version starts')
        self.assertNotEqual(self.objective(), first)
        for words, status in (('A goal of the person’s', 'complete'), (self.objective() + ' again', 'active')):
            with self.subTest(words=words):
                self.client.goals[self.tid] = dict(objective=words, status=status, createdAt=99)
                self.assertTrue(self.reconcile()['foreign'], "the person's words, or one still running: left alone")

    def test_a_finished_goal_in_its_agents_own_words_gives_way_to_a_version_started_after_it(self):
        # Nov 26, a project's report: its lead set the version's goal in its own words; finished, it read as the
        # person's, and the next version could not set its own until the lead adopted one by hand
        lead.update(self.root, lambda g: g.update(members=[str(self.root)]))
        started = board.now()
        def nxt(g):
            g['checkpoints'][0]['state'] = 'accepted'
            g['checkpoints'].append(dict(id='M2', milestone='M2', outcome='Next', definition='R2 works', items=['R2'],
                                         state='active', run=1, started_at=started))
            g['active_checkpoint'] = 'M2'
        lead.update(self.root, nxt)
        plan = self.root / 'ROADMAP.md'
        plan.write_text(plan.read_text().replace('- [~] R1', '- [x] R1'))
        at = board.epoch(started)
        self.client.goals[self.tid] = dict(objective='Finish R1 in my own words', status='complete', createdAt=at - 600)
        result = self.reconcile()
        self.assertNotIn('foreign', result)
        [setter] = self.client.setters()
        self.assertEqual((setter['objective'], setter['status']), (self.objective(), 'active'), 'the new version starts')
        for created, status in ((at + 60, 'complete'), (at - 600, 'active')):
            with self.subTest(created=created, status=status):
                self.client.goals[self.tid] = dict(objective='A goal of the person’s', status=status, createdAt=created)
                self.assertTrue(self.reconcile()['foreign'], 'set after the start, or still running: left alone')

    def test_a_version_released_while_the_lead_is_busy_starts_on_its_first_idle(self):
        # Nov 26, a project's report: the next version was released while its lead was busy; its finished goal, from the
        # version before, was taken as settled for the new one, and no goal was ever set for it
        lead.update(self.root, lambda g: g.update(members=[str(self.root)]))
        self.own('complete')
        self.assertTrue(self.objective().endswith(progress.LEAD_HANDOFF))
        self.reconcile()
        def nxt(g):
            g['checkpoints'][0]['state'] = 'accepted'
            g['checkpoints'].append(dict(id='M2', milestone='M2', outcome='Next', definition='R2 works', items=['R2'],
                                         state='active', run=1))
            g['active_checkpoint'] = 'M2'
        lead.update(self.root, nxt)
        plan = self.root / 'ROADMAP.md'
        plan.write_text(plan.read_text().replace('- [~] R1', '- [x] R1'))
        with patch.object(continuation, 'safe_arm', return_value=False):
            result = continuation.tick(self.root, force=True)          # its turn ends, still busy
            self.assertEqual(result['hold'], 'waiting for a free console to set the goal')
            for _ in range(3):
                continuation._last.clear()
                continuation.tick(self.root)
        self.assertEqual(self.client.setters(), [], 'nothing set while it is busy')
        continuation.tick(self.root)
        [setter] = self.client.setters()
        self.assertEqual((setter['objective'], setter['status']), (self.objective(), 'active'), 'set at its first idle')
        self.assertTrue(setter['objective'].endswith(progress.LEAD_HANDOFF))
        self.client.calls.clear()
        for _ in range(3):
            continuation.tick(self.root)
        self.assertEqual(self.client.setters(), [], 'and once')
        lead.update(self.root, lambda g: g['checkpoints'][1].update(state='review'))
        self.client.goals[self.tid]['status'] = 'complete'
        continuation.tick(self.root, force=True)
        self.client.calls.clear()
        for _ in range(3):
            continuation.tick(self.root)
        self.assertEqual(self.client.calls, [], 'its own version finished: quiet again, no look each tick')

    def test_next_version_arms_after_compaction_before_the_next_prompt(self):
        old = self.own('paused', paused_by='no bounded version selected', manual_stop=False)
        old_scope = continuation.status(self.root)['scope']
        next_version = dict(self.checkpoint, id='M1-R2', items=['R2'], state='planned', run=0)
        def select(g):
            g['checkpoints'][0]['state'] = 'accepted'
            g['checkpoints'].append(next_version)
        lead.update(self.root, select)
        plan = self.root / 'ROADMAP.md'
        plan.write_text(plan.read_text().replace('- [~] R1', '- [x] R1'))
        progress.start(self.root, next_version['id'], actor=self.root, source=self.root)
        new_scope = continuation.scope(lead.info(self.root), self.root)
        with patch.object(continuation, 'safe_arm', return_value=False):
            waiting = continuation.after_turn(self.root)
        self.assertEqual(waiting['hold'], 'waiting for a free console to set the goal')
        self.assertEqual(waiting['settled']['scope'], new_scope)
        self.assertEqual(waiting['scope'], old_scope)
        self.assertEqual(waiting['paused_by'], 'no bounded version selected')
        self.assertFalse(waiting['manual_stop'])
        self.assertEqual(self.client.goals[self.tid], old)

        rollout = self.root / 'rollout.jsonl'
        start = dict(type='event_msg', payload=dict(type='task_started', turn_id='compact'))
        middle = dict(type='compacted', payload=dict(message='Native summary'))
        end = dict(type='event_msg', payload=dict(type='task_complete', turn_id='compact'))
        rollout.write_text(json.dumps(start) + '\n')
        job = dict(id='0123456789abcdef', session=self.tid, phase='prepared', source=str(rollout),
                   boundary=rollout.stat().st_size, carry='Keep the agreed scope.')
        atomic_json(context.file(self.root), dict(job=job))
        self.assertEqual(continuation.tick(self.root)['hold'], 'context refresh')
        with rollout.open('a') as stream:
            stream.write(json.dumps(middle) + '\n')
        self.assertEqual(continuation.tick(self.root)['hold'], 'context refresh')
        self.assertEqual(self.client.setters(), [])

        with rollout.open('a') as stream:
            stream.write(json.dumps(end) + '\n')
        result = continuation.tick(self.root)
        self.assertEqual(self.client.setters(),
                         [dict(threadId=self.tid, objective=self.objective(), status='active')])
        self.assertEqual(result['scope'], new_scope)
        self.assertEqual(result['last_status'], 'active')
        self.assertIsNone(result['paused_by'])
        self.assertEqual(context.read(context.file(self.root))['job']['phase'], 'prepared')
        prompt = dict(hook_event_name='SessionStart', source='compact', session_id=self.tid,
                      transcript_path=str(rollout), cwd=str(self.root))
        self.assertIn(job['carry'], context.on_prompt(self.root, 'codex', prompt))

    def test_receipt_without_native_identity_cannot_claim_existing_goal(self):
        goal = self.own()
        receipt = continuation.status(self.root)
        receipt.pop('native_created')
        continuation.save(self.root, receipt, 0)
        self.assertTrue(self.reconcile()['foreign'])
        self.assertEqual(self.client.setters(), [])
        self.assertEqual(self.client.goals[self.tid], goal)

    def test_replaced_native_goal_is_foreign(self):
        self.own()
        self.client.goals[self.tid]['createdAt'] += 1
        self.assertTrue(self.reconcile(forced_hold='blocking decision')['foreign'])
        self.assertEqual(self.client.setters(), [])

    def test_explicit_adoption_does_not_automatically_resume_person_pause(self):
        self.client.goals[self.tid] = dict(objective='Personal goal', status='paused', createdAt=44)
        adopted = continuation.adopt(self.root)
        self.assertEqual(adopted['objective'], 'Personal goal')
        self.assertTrue(adopted['manual_stop'])
        self.reconcile()
        self.assertEqual(self.client.setters(), [])
        continuation.resume(self.root)
        self.assertEqual(self.client.setters()[-1]['status'], 'active')
        self.assertEqual(self.client.goals[self.tid]['objective'], self.objective())

    def test_a_pause_set_while_goal_control_is_down_shows_as_the_hold_not_the_resume_before_it(self):
        # Dec 12, a project's report: resume, then pause with its reason, with no goal control; the report still said
        # explicit resume
        self.socket.unlink()
        resumed = continuation.resume(self.root)
        self.assertIn('Native goal control is unavailable', resumed['error'])
        progress.pause(self.root, True, by=self.root, why='waiting on a rename fix')
        held = continuation.tick(self.root)
        self.assertEqual(held['hold'], 'paused by lead: waiting on a rename fix')
        self.assertEqual(continuation.status(self.root)['hold'], 'paused by lead: waiting on a rename fix')
        self.assertEqual(self.client.calls, [])

    def test_explicit_resume_never_adopts_foreign_goal(self):
        self.client.goals[self.tid] = dict(objective='Personal', status='paused', createdAt=44)
        result = continuation.resume(self.root)
        self.assertTrue(result['foreign'])
        self.assertEqual(self.client.setters(), [])

    def test_lost_activation_response_is_read_not_retried(self):
        self.client.lost = True
        with self.assertRaises(RPCError):
            self.reconcile()
        pending = continuation.status(self.root)
        self.assertEqual(pending['pending']['status'], 'active')
        self.assertEqual(pending['outcome'], 'unknown')
        result = self.reconcile()
        self.assertNotIn('pending', result)
        self.assertEqual(result['outcome'], 'confirmed')
        self.assertEqual(len(self.client.setters()), 1)

    def test_lost_activation_accepts_native_completion_pause_and_limits(self):
        for state in ('complete', 'paused', 'blocked', 'usageLimited', 'budgetLimited'):
            with self.subTest(state=state):
                continuation.save(self.root, {}, 0)
                self.client.goals.clear()
                self.client.calls.clear()
                self.client.lost = True
                self.client.result_status = state
                with self.assertRaises(RPCError):
                    self.reconcile()
                result = self.reconcile()
                self.assertNotIn('pending', result)
                self.assertEqual(result['last_status'], state)
                self.assertEqual(len(self.client.setters()), 1)

    def test_unconfirmed_activation_is_never_blindly_retried(self):
        self.client.reject = True
        with self.assertRaises(RPCError):
            self.reconcile()
        self.client.reject = False
        for _ in range(3):
            result = self.reconcile()
            self.assertIn('uncertain', result['error'])
            self.assertIn('pending', result)
        self.assertEqual(len(self.client.setters()), 1)
        with self.assertRaisesRegex(ValueError, 'uncertain'):
            continuation.resume(self.root)

    def test_uncertain_pause_requires_actual_stopped_goal(self):
        self.own()
        self.client.reject = True
        with self.assertRaises(RPCError):
            self.reconcile(forced_hold='blocking decision')
        self.client.reject = False
        self.assertIn('uncertain', self.reconcile(forced_hold='blocking decision')['error'])
        self.assertEqual(len(self.client.setters()), 1)
        self.client.goals[self.tid]['status'] = 'paused'
        confirmed = self.reconcile(forced_hold='blocking decision')
        self.assertNotIn('pending', confirmed)
        self.assertTrue(confirmed['native_stopped'])
        self.assertEqual(confirmed['paused_by'], 'blocking decision')

    def test_explicit_clear_is_receipted_and_stops_until_explicit_continue(self):
        self.own()
        def persisted(client, tid, params):
            receipt = continuation.status(self.root)
            self.assertEqual(receipt['pending'], dict(clear=True))
            self.assertEqual(receipt['pending_thread'], tid)
            self.assertEqual(receipt['outcome'], 'unknown')
        self.client.before_set = persisted
        result = continuation.clear(self.root)
        self.assertTrue(result['cleared'])
        self.assertTrue(result['manual_stop'])
        self.assertNotIn(self.tid, self.client.goals)
        self.client.before_set = None
        self.reconcile()
        self.assertEqual(self.client.setters(), [])
        continuation.resume(self.root)
        self.assertEqual(self.client.goals[self.tid]['status'], 'active')

    def test_explicit_clear_refuses_foreign_goal(self):
        self.client.goals[self.tid] = dict(objective='Personal', status='active', createdAt=100)
        with self.assertRaisesRegex(ValueError, 'belongs to the person'):
            continuation.clear(self.root)
        self.assertEqual([m for m, _ in self.client.calls if m != 'thread/goal/get'], [])

    def test_explicit_clear_allows_an_explicit_new_scope_to_start(self):
        self.own()
        continuation.clear(self.root)
        lead.update(self.root, lambda g: g['checkpoints'][0].update(run=2))
        self.reconcile()
        self.assertEqual(self.client.goals[self.tid]['status'], 'active')
        self.assertEqual(len(self.client.setters()), 1)

    def test_lost_clear_response_reconciles_absence_without_retry(self):
        self.own()
        self.client.lost = True
        with self.assertRaises(RPCError):
            continuation.clear(self.root)
        self.assertEqual(continuation.status(self.root)['pending'], dict(clear=True))
        result = self.reconcile()
        self.assertTrue(result['cleared'])
        self.assertNotIn('pending', result)
        self.assertEqual(len([m for m, _ in self.client.calls if m == 'thread/goal/clear']), 1)
        self.assertEqual(self.client.setters(), [])

    def test_uncertain_clear_is_not_retried_and_missing_activation_can_be_recovered(self):
        self.own()
        self.client.reject = True
        with self.assertRaises(RPCError):
            continuation.clear(self.root)
        self.client.reject = False
        self.assertIn('uncertain', self.reconcile()['error'])
        with self.assertRaisesRegex(ValueError, 'uncertain'):
            continuation.clear(self.root)
        self.assertEqual(len([m for m, _ in self.client.calls if m == 'thread/goal/clear']), 1)
        continuation.save(self.root, {}, 0)
        self.client.goals.clear()
        self.client.reject = True
        with self.assertRaises(RPCError):
            self.reconcile()
        self.client.reject = False
        result = continuation.clear(self.root)
        self.assertTrue(result['manual_stop'])
        self.assertNotIn('pending', result)
        self.reconcile()
        self.assertNotIn(self.tid, self.client.goals)

    def test_active_pause_response_keeps_uncertain_intent(self):
        self.own()
        self.client.result_status = 'active'
        with self.assertRaisesRegex(ValueError, 'confirmed its pause'):
            self.reconcile(forced_hold='context refresh')
        result = self.reconcile(forced_hold='context refresh')
        self.assertIn('pending', result)
        self.assertFalse(result['native_stopped'])
        self.assertEqual(len(self.client.setters()), 1)

    def test_stale_generation_cannot_dispatch_or_save_receipt(self):
        value = dict(continuation.status(self.root))
        lead.update(self.root, lambda g: g.update(generation=1))
        with self.assertRaisesRegex(ValueError, 'Lead changed'):
            continuation.dispatch(self.root, self.client, self.tid, dict(objective=self.objective(), status='active'), value, 0)
        with self.assertRaisesRegex(ValueError, 'lead changed'):
            continuation.save(self.root, value, 0)
        self.assertEqual(self.client.calls, [])

    def test_changed_goal_or_native_pause_before_setter_is_preserved(self):
        for state in ('foreign', 'paused', 'budgetLimited'):
            with self.subTest(state=state):
                self.client.calls.clear()
                self.own()
                lead.update(self.root, lambda g: g['checkpoints'][0].update(outcome='Changed wording ' + state))
                reads = []
                def change(client, tid):
                    reads.append(tid)
                    if len(reads) == 2:
                        if state == 'foreign':
                            client.goals[tid] = dict(objective='Personal replacement', status='active', createdAt=99)
                        else:
                            client.goals[tid]['status'] = state
                self.client.before_get = change
                with self.assertRaisesRegex(ValueError, 'changed before dispatch'):
                    self.reconcile()
                self.assertEqual(self.client.setters(), [])
                self.client.before_get = None

    def test_new_hold_or_busy_input_before_dispatch_prevents_activation(self):
        with patch.object(progress, 'hold', side_effect=[None, 'blocking decision']):
            with self.assertRaisesRegex(ValueError, 'boundary changed'):
                self.reconcile()
        self.assertEqual(self.client.setters(), [])
        with patch.object(continuation, 'safe_arm', side_effect=[True, False]):
            with self.assertRaisesRegex(ValueError, 'became busy'):
                self.reconcile()
        self.assertEqual(self.client.setters(), [])

    def test_changed_authoritative_thread_before_dispatch_is_not_armed(self):
        receipt = continuation.status(self.root)
        session = context.session(self.root)
        atomic_json(context.file(self.root, 'context-session.json'), dict(session, id='replacement-thread'))
        with self.assertRaisesRegex(ValueError, 'authoritative conversation changed'):
            continuation.dispatch(self.root, self.client, self.tid,
                                  dict(objective=self.objective(), status='active'), receipt, 0)
        self.assertEqual(self.client.calls, [])

    def test_person_pause_and_clear_are_not_automatically_overridden(self):
        for cleared in (False, True):
            with self.subTest(cleared=cleared):
                self.client.calls.clear()
                self.own()
                if cleared:
                    self.client.goals.pop(self.tid)
                else:
                    self.client.goals[self.tid]['status'] = 'paused'
                result = self.reconcile()
                self.assertTrue(result['manual_stop'])
                self.reconcile()
                self.assertEqual(self.client.setters(), [])
                continuation.resume(self.root)
                self.assertEqual(self.client.goals[self.tid]['status'], 'active')
                self.assertEqual(len(self.client.setters()), 1)

    def test_native_limits_are_preserved_even_on_explicit_resume(self):
        for state in ('blocked', 'usageLimited', 'budgetLimited'):
            with self.subTest(state=state):
                self.client.calls.clear()
                self.own(state)
                self.assertEqual(self.reconcile()['native_stop'], state)
                result = continuation.resume(self.root)
                self.assertEqual(result['native_stop'], state)
                self.assertEqual(self.client.goals[self.tid]['status'], state)
                self.assertEqual(self.client.setters(), [])

    def test_completed_scope_is_not_reopened_by_generation_or_wording(self):
        self.own('complete')
        self.reconcile()
        lead.update(self.root, lambda g: g.update(generation=1))
        lead.update(self.root, lambda g: g['checkpoints'][0].update(outcome='Refined wording'))
        result = self.reconcile()
        self.assertEqual(result['last_status'], 'complete')
        self.assertEqual(self.client.setters(), [])
        lead.update(self.root, lambda g: g['checkpoints'][0].update(run=2))
        self.reconcile()
        self.assertEqual(self.client.setters()[-1]['status'], 'active')

    def test_idle_active_goal_wakes_once_only_for_its_own_quiet_host(self):
        from colony import carryon, lingering
        goal = self.own()
        self.client.threads = {self.tid: 'idle', 'other': 'idle'}
        with (patch.object(board, 'projects', return_value=[self.root]),
              patch.object(console, 'running', return_value=True),
              patch.object(console, 'snapshot', return_value={'state': 'idle', 'lines': []}),
              patch.object(console, 'drafting', return_value=False), patch.object(console, 'attached', return_value=False),
              patch.object(console, 'switching', return_value=None), patch.object(codex_remote, 'alive', return_value=True),
              patch.object(lingering, 'commands', return_value=[]) as commands,
              patch.object(console, 'type_into', return_value=True) as send):
            self.assertTrue(carryon.work.of(self.root).busy, 'the goal still protects the console from restart')
            carryon._idle.clear()
            self.addCleanup(carryon._idle.clear)
            carryon.tick(now=0)
            carryon.tick(now=carryon.IDLE - 1)
            send.assert_not_called()
            for state in ('active', 'unknown'):
                self.client.threads['other'] = state
                carryon.tick(now=700)
            self.client.threads['other'] = 'idle'
            self.client.goals['other'] = dict(status='active')
            carryon.tick(now=710)
            del self.client.goals['other']
            for state in ('paused', 'usageLimited', 'blocked', 'complete'):
                goal['status'] = state
                carryon.tick(now=720)
            goal['status'] = 'active'
            goal['createdAt'] += 1
            carryon.tick(now=730)
            goal['createdAt'] -= 1
            commands.return_value = [dict(pid=12)]
            carryon.tick(now=740)
            commands.return_value = []
            with patch.object(carryon, 'talking', return_value=True):
                carryon.tick(now=750)
            with patch.object(progress, 'hold', return_value='blocking decision'):
                carryon.tick(now=760)
            with patch('colony.hand.running', return_value=[dict(program='codex')]):
                carryon.tick(now=770)
            send.assert_not_called()
            carryon.tick(now=800)
            send.assert_called_once()
            self.assertIn('M1 is active', send.call_args.args[1])
            self.assertEqual(self.client.setters(), [])
            carryon._idle.clear()
            carryon.tick(now=900)
            carryon.tick(now=1600)
            send.assert_called_once()
            self.client.goals[self.tid]['status'] = 'complete'
            self.reconcile()
            carryon.tick(now=1700)
            self.assertEqual(send.call_count, 2, 'completion still gets its own handoff')
            self.assertIn('ended', send.call_args.args[1])

    def test_an_idle_lead_gets_one_handoff_after_native_completion_before_presentation(self):
        from colony import carryon
        self.own('complete')
        self.reconcile()
        plan = self.root / 'ROADMAP.md'
        plan.write_text(plan.read_text().replace('[~]', '[x]').replace('[ ]', '[x]'))
        current = progress.current(self.root)
        with patch.object(board, 'projects', return_value=[self.root]), \
             patch.object(console, 'running', return_value=True), patch.object(console, 'snapshot', return_value={'state': 'idle'}), \
             patch.object(console, 'drafting', return_value=False), patch.object(console, 'attached', return_value=False), \
             patch.object(carryon.work, 'of') as work, patch.object(console, 'type_into', return_value=True) as send:
            work.return_value.busy = False
            carryon._idle.clear()
            carryon.tick(now=1000)
            self.client.goals[self.tid]['status'] = 'paused'
            carryon.tick(now=1700)
            send.assert_not_called()
            self.client.goals[self.tid]['status'] = 'complete'
            carryon.tick(now=1800)
            send.assert_called_once()
            self.assertIn(current['id'], send.call_args.args[1])
            self.assertIn(progress.LEAD_HANDOFF, send.call_args.args[1])
            self.assertEqual(self.client.setters(), [])
            carryon._idle.clear()
            carryon.tick(now=1900)
            carryon.tick(now=2600)
            send.assert_called_once()

    def test_started_work_continues_past_inferred_order_but_obeys_written_dependencies_and_holds(self):
        from colony import carryon
        plan = self.root / 'ROADMAP.md'
        template = '## M1 — Build\n- [ ] R1 Earlier work. On hold: waiting for materials\n- [~] R2 Next piece{}\n'
        plan.write_text(template.format(''))
        lead.update(self.root, lambda g: g['checkpoints'][0].update(items=['R2']))
        self.assertEqual(carryon.startable(self.root), ['R2'])
        self.assertEqual(self.reconcile()['last_status'], 'active')
        for suffix in (' (after R1)', '. On hold: waiting for a sample'):
            plan.write_text(template.format(suffix))
            self.assertEqual(carryon.startable(self.root), [])
            self.assertEqual(self.reconcile()['last_status'], 'paused')
            plan.write_text(template.format(''))
            self.assertEqual(self.reconcile()['last_status'], 'active')

    def test_idle_lead_checks_inferred_order_once_after_acceptance(self):
        from colony import carryon
        plan = self.root / 'ROADMAP.md'
        plan.write_text('## M1 — Build\n- [x] R1 First version\n- [ ] R2 Supplies. On hold: delivery\n'
                        '- [ ] R3 Instructions\n- [ ] R4 Assembly (after R2)\n### Later\n- [~] R5 Extra\n')
        lead.update(self.root, lambda g: g['checkpoints'][0].update(state='accepted', items=['R1'], decided_at=board.now()))
        lead.update(self.root, lambda g: g.pop('active_checkpoint'))
        self.assertEqual(carryon.roadmap_work(self.root), ([], ['R3']))
        with (patch.object(board, 'projects', return_value=[self.root]),
              patch.object(console, 'running', return_value=True), patch.object(console, 'snapshot', return_value={'state': 'idle'}),
              patch.object(console, 'drafting', return_value=False), patch.object(console, 'attached', return_value=False),
              patch.object(carryon.work, 'of') as work, patch.object(console, 'type_into', return_value=True) as send):
            work.return_value.busy = False
            carryon._idle.clear()
            progress.pause(self.root, True)
            carryon.tick(now=1000)
            carryon.tick(now=1800)
            send.assert_not_called()
            progress.pause(self.root, False)
            carryon.tick(now=1900)
            send.assert_called_once()
            self.assertIn('only recorded dependency for R3', send.call_args.args[1])
            self.assertIsNone(progress.current(self.root))
            carryon._idle.clear()
            plan.write_text(plan.read_text() + '\n')
            carryon.tick(now=2000)
            carryon.tick(now=2800)
            send.assert_called_once()
            plan.write_text(plan.read_text().replace('[ ] R3', '[~] R3'))
            carryon.tick(now=2900)
            self.assertEqual(send.call_count, 2)
            self.assertIn('items that can start: R3', send.call_args.args[1])
            self.assertIn('R3 in progress without an active checkpoint', send.call_args.args[1])
            self.assertIn('colony progress --start', send.call_args.args[1])

    def test_a_lead_that_missed_its_handoff_just_after_an_acceptance_is_woken_sooner(self):
        from colony import carryon
        plan = self.root / 'ROADMAP.md'
        plan.write_text('## M1 — Build\n- [x] R1 First version\n- [ ] R2 Next piece\n')
        lead.update(self.root, lambda g: g.pop('active_checkpoint'))
        start = time.time()
        for ago, woken_at in ((60, carryon.SOON + 1), (2 * carryon.JUST_ACCEPTED, carryon.IDLE + 1)):
            decided = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(start - ago))
            lead.update(self.root, lambda g: g['checkpoints'][0].update(state='accepted', items=['R1'], decided_at=decided))
            with (patch.object(board, 'projects', return_value=[self.root]),
                  patch.object(console, 'running', return_value=True), patch.object(console, 'snapshot', return_value={'state': 'idle'}),
                  patch.object(console, 'drafting', return_value=False), patch.object(console, 'attached', return_value=False),
                  patch.object(carryon, 'woke', return_value=None), patch.object(carryon, 'talking', return_value=False),
                  patch.object(carryon.work, 'of') as work, patch.object(console, 'type_into', return_value=True) as send):
                work.return_value.busy = False
                carryon._idle.clear()
                carryon.tick(now=start)
                carryon.tick(now=start + woken_at - 2)
                send.assert_not_called()
                carryon.tick(now=start + woken_at)
                send.assert_called_once()
                self.assertIn('R2', send.call_args.args[1])

    def test_context_hold_pauses_once_and_lifts_with_the_live_refresh_job(self):
        self.own()
        atomic_json(context.file(self.root), dict(job=dict(session=self.tid, phase='requested')))
        self.assertTrue(continuation.hold(self.root))
        paused = continuation.status(self.root)
        self.assertEqual(paused['paused_by'], 'context refresh')
        self.assertEqual(self.client.goals[self.tid]['status'], 'paused')
        self.assertTrue(continuation.hold(self.root))
        continuation.tick(self.root, force=True)
        self.assertEqual(len(self.client.setters()), 1)
        atomic_json(context.file(self.root), dict(job=dict(session=self.tid, phase='restored')))
        continuation.tick(self.root)
        self.assertEqual(self.client.goals[self.tid]['status'], 'active')
        self.assertEqual(len(self.client.setters()), 2)

    def test_widened_checkpoint_after_refresh_survives_a_failed_read_and_resumes_once(self):
        self.own('paused', paused_by='context refresh')
        def widen(g):
            g['checkpoints'][0].update(outcome='large outcome ' * 100, definition='verify ' * 390)
        lead.update(self.root, widen)
        self.socket.unlink()
        self.assertIn('unavailable', continuation.tick(self.root)['error'])
        self.socket.touch()
        with patch.object(continuation, 'safe_arm', return_value=False):
            continuation.tick(self.root)
        self.assertFalse(self.client.setters())
        result = continuation.tick(self.root)
        continuation.tick(self.root)
        self.assertEqual(len(self.client.setters()), 1)
        self.assertEqual(result['last_status'], 'active')
        self.assertNotIn('pending', result)
        self.assertLessEqual(len(result['objective']), 4000)
        self.assertIn('Work only on R1, R2.', result['objective'])
        self.assertIn(progress.current(self.root)['definition'], result['objective'])
        self.assertIn('colony progress', result['objective'])
        for text in ('A', 'B'):
            lead.update(self.root, lambda g: g['checkpoints'][0].update(definition=text * 5000, outcome='X' * 5000))
            compact = self.objective()
            self.assertLessEqual(len(compact), 4000)
            self.assertIn('Work only on R1, R2.', compact)
            self.assertIn('colony progress', compact)
            self.assertEqual(progress.current(self.root)['definition'], text * 5000)
            self.assertNotEqual(compact, result['objective'])
            result = dict(objective=compact)

    def test_context_refresh_cannot_adopt_foreign_or_lift_person_pause(self):
        self.client.goals[self.tid] = dict(objective='Personal', status='active', createdAt=55)
        self.assertFalse(continuation.hold(self.root))
        continuation.tick(self.root, force=True)
        self.assertEqual(self.client.setters(), [])
        self.own('paused')
        self.assertTrue(continuation.hold(self.root))
        continuation.tick(self.root, force=True)
        self.assertTrue(continuation.status(self.root)['manual_stop'])
        self.assertEqual(self.client.setters(), [])

    def rollout(self, tokens, *exchange):
        events = [dict(type='response_item', payload=dict(type='message', role='user', content=[dict(type='input_text', text=exchange[0])])),
                  dict(type='event_msg', payload=dict(type='item_completed', item=dict(type='AgentMessage', content=[dict(type='Text', text=exchange[1])])))
                  ] if exchange else []
        events.append(dict(type='event_msg', payload=dict(type='token_count', info=dict(
            last_token_usage=dict(total_tokens=tokens), model_context_window=200_000))))
        (self.root / 'rollout.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in events))

    def test_new_conversation_mid_refresh_leaves_no_hold(self):
        self.own()
        self.rollout(10)
        atomic_json(context.file(self.root), dict(job=dict(id='0123456789abcdef', session=self.tid,
                                                          phase='requested', asked=time.time())))
        self.assertTrue(continuation.hold(self.root))
        self.assertEqual(self.client.goals[self.tid]['status'], 'paused')
        result = self.reconcile(tid='new-thread')
        self.assertIsNone(progress.hold(self.root, self.root))
        self.assertEqual(self.client.goals.get('new-thread', {}).get('status'), 'active')
        self.assertIsNone(result['hold'])
        context.tick(self.root)
        self.assertNotIn('job', context.read(context.file(self.root)))

    def test_refresh_that_stays_above_threshold_does_not_flap_continuation(self):
        self.own()
        self.rollout(150_000)
        atomic_json(context.file(self.root), dict(last=time.time(), retry_after=0, ineffective='Still above.',
                                                  job=dict(id='0123456789abcdef', session=self.tid, phase='restored')))
        with patch.object(context, 'safe', return_value=True), patch.object(console, 'type_into') as typed:
            for _ in range(3):
                context.tick(self.root)
                continuation.tick(self.root)
        typed.assert_not_called()
        self.assertEqual(self.client.setters(), [])
        self.assertEqual(self.client.goals[self.tid]['status'], 'active')

    def test_due_refresh_holds_continuation_until_its_request_is_sent(self):
        self.own()
        self.rollout(150_000, 'Keep going.', 'Done.')
        with patch.object(context, 'safe', return_value=False), patch.object(console, 'type_into') as typed:
            context.tick(self.root)
            for _ in range(3):
                continuation.tick(self.root)  # Busy input finishing its turn; nothing may re-arm meanwhile.
            typed.assert_not_called()
        self.assertEqual(context.read(context.file(self.root))['job']['phase'], 'due')
        self.assertEqual(self.client.goals[self.tid]['status'], 'paused')
        self.assertEqual(len(self.client.setters()), 1)
        with patch.object(context, 'safe', return_value=True), patch.object(console, 'type_into', return_value=True) as typed:
            context.tick(self.root)
        self.assertIn('Context carry-over', typed.call_args.args[1])
        self.assertEqual(context.read(context.file(self.root))['job']['phase'], 'requested')
        self.assertEqual(len(self.client.setters()), 1)

    def test_new_conversation_drains_owned_old_goal_before_activation(self):
        self.own()
        checked = []
        def persisted(client, tid, params):
            receipt = continuation.status(self.root)
            self.assertEqual(receipt['pending_thread'], tid)
            checked.append(tid)
            if tid == 'new-thread':
                self.assertEqual(client.goals[self.tid]['status'], 'paused')
        self.client.before_set = persisted
        result = self.reconcile(tid='new-thread')
        self.assertEqual(checked, [self.tid, 'new-thread'])
        self.assertEqual(result['thread'], 'new-thread')
        self.assertEqual(self.client.goals['new-thread']['status'], 'active')

    def test_new_conversation_does_not_escape_pause_completion_or_native_limit(self):
        for state in ('paused', 'complete', 'budgetLimited'):
            with self.subTest(state=state):
                self.client.calls.clear()
                self.client.goals.clear()
                self.own(state)
                result = self.reconcile(tid='new-thread')
                self.assertEqual(self.client.setters(), [])
                self.assertNotIn('new-thread', self.client.goals)
                self.assertTrue(result.get('manual_stop') or result.get('native_stop') or result.get('completed_scope'))

    def test_new_conversation_never_pauses_foreign_old_goal(self):
        self.own()
        self.client.goals[self.tid] = dict(objective='Personal replacement', status='active', createdAt=100)
        result = self.reconcile(tid='new-thread')
        self.assertTrue(result['foreign'])
        self.assertFalse(result['native_stopped'])
        self.assertEqual(self.client.setters(), [])

    def test_new_conversation_and_explicit_resume_cannot_evade_native_limit(self):
        self.own('budgetLimited')
        self.reconcile(tid='new-thread')
        continuation.resume(self.root)
        self.assertEqual(self.client.setters(), [])
        self.assertEqual(self.client.goals[self.tid]['status'], 'budgetLimited')

    def test_previous_conversation_goal_is_paused_once_then_forgotten(self):
        self.own()
        self.reconcile(tid='new-thread')
        self.assertEqual(self.client.goals[self.tid]['status'], 'paused')
        self.client.calls.clear()
        self.client.goals[self.tid]['status'] = 'active'  # The person resumed it there themselves.
        lead.update(self.root, lambda g: g['checkpoints'][0].update(run=2))
        result = self.reconcile(tid='new-thread')
        self.assertNotIn(self.tid, [params['threadId'] for _, params in self.client.calls])
        self.assertNotIn('retired', result)
        self.assertEqual(self.client.goals['new-thread']['objective'], self.objective())
        self.assertEqual(self.client.goals[self.tid]['status'], 'active')

    def test_helper_delivery_or_sync_conflict_pauses_owned_continuation(self):
        self.assigned()
        self.own(root=self.helper, tid='helper-thread')
        lead.update(self.root, lambda g: g['assignments']['R1'].update(state='integrated'))
        result = continuation.tick(self.helper)
        self.assertEqual(result['last_status'], 'paused')
        self.assertIn('delivered', result['hold'])
        calls = len(self.client.calls)
        for _ in range(3):
            continuation.tick(self.helper)
        self.assertEqual(len(self.client.calls), calls)
        lead.update(self.root, lambda g: g['assignments']['R1'].update(state='working', sync_error='Engagement sync conflict'))
        self.client.calls.clear()
        self.own(root=self.helper, tid='helper-thread')
        result = continuation.tick(self.helper)
        self.assertEqual(result['last_status'], 'paused')
        self.assertIn('sync', result['hold'])

    def test_helper_continues_same_goal_through_its_own_integration_and_delivery(self):
        self.assigned()
        self.own(root=self.helper, tid='helper-thread')
        before = continuation.scope(lead.info(self.helper), self.helper)
        for state in ('working', 'handback', 'testing', 'deploying'):
            with self.subTest(state=state):
                lead.update(self.root, lambda g: g['assignments']['R1'].update(state=state))
                self.assertEqual(continuation.scope(lead.info(self.helper), self.helper), before)
                result = continuation.tick(self.helper)
                self.assertEqual(result['last_status'], 'active')
                self.assertIsNone(result['hold'])
                self.assertEqual(self.client.setters(), [])

    def test_lone_project_without_selected_checkpoint_has_no_provider_or_rpc_calls(self):
        lead.update(self.root, lambda g: g.update(members=[str(self.root)], checkpoints=[], goals={}))
        lead.update(self.root, lambda g: g.pop('active_checkpoint', None))
        with patch.object(providers, 'of') as provider, patch('colony.codex_rpc.Client') as rpc:
            continuation.tick(self.root)
            continuation.after_turn(self.root)
            continuation.tick_all()
            continuation.hold(self.root)
            provider.assert_not_called()
            rpc.assert_not_called()

    def test_dormant_unassigned_helper_has_no_provider_or_rpc_calls(self):
        with patch.object(providers, 'of') as provider, patch('colony.codex_rpc.Client') as rpc:
            continuation.tick(self.helper)
            continuation.after_turn(self.helper)
            continuation.hold(self.helper)
            provider.assert_not_called()
            rpc.assert_not_called()

    def test_terminal_review_or_native_stop_does_not_poll_or_wake(self):
        for state in ('paused', 'complete', 'budgetLimited'):
            with self.subTest(state=state):
                self.own(state, paused_by='version waiting for human review' if state == 'paused' else None)
                lead.update(self.root, lambda g: g['checkpoints'][0].update(state='review'))
                continuation.tick(self.root, force=True)
                self.client.calls.clear()
                with patch.object(console, 'type_into') as typed:
                    for _ in range(4):
                        continuation.tick(self.root)
                    self.assertEqual(self.client.calls, [])
                    typed.assert_not_called()

    def test_console_lead_is_woken_again_only_after_its_work_changes(self):
        (self.root / '.board' / 'settings.json').write_text(json.dumps(dict(provider='claude')))
        (self.root / '.gitignore').write_text('.board/\n')
        for args in (('init', '-q'), ('config', 'user.name', 'Fixture'),
                     ('config', 'user.email', 'fixture@users.noreply.github.com'), ('add', '--all'), ('commit', '-qm', 'Start')):
            lead.git(self.root, *args)
        plan = self.root / 'ROADMAP.md'
        with patch.object(console, 'type_into', return_value=True) as typed:
            continuation.tick(self.root)
            for _ in range(3):
                continuation.after_turn(self.root)  # Turns that changed nothing earn no wake.
            self.assertEqual(typed.call_count, 1)
            self.assertNotIn('Read the canonical', typed.call_args.args[1])
            (self.root / 'work.txt').write_text('progress')
            lead.git(self.root, 'add', '--all'); lead.git(self.root, 'commit', '-qm', 'Progress')
            continuation.after_turn(self.root)
            plan.write_text(plan.read_text().replace('[ ] R2', '[~] R2'))
            continuation.after_turn(self.root)
            lead.update(self.root, lambda g: g['assignments'].update(R9=dict(item='R9', owner=str(self.helper), state='working')))
            continuation.after_turn(self.root)
            self.assertEqual(typed.call_count, 4)
            progress.pause(self.root, True)
            continuation.after_turn(self.root)
            self.assertEqual(continuation.status(self.root)['hold'], 'person paused')
            progress.pause(self.root, False)
            continuation.tick(self.root)
            continuation.after_turn(self.root)
            self.assertEqual(typed.call_count, 5)
            # Nov 24: a lead holding its version on parts in the mail read, on the person's board, as their pause
            progress.pause(self.root, True, by=self.root, why='waiting on parts')
            continuation.after_turn(self.root)
            self.assertEqual(continuation.status(self.root)['hold'], f'paused by {self.root.name}: waiting on parts')
            progress.pause(self.root, False)
            self.assertNotIn('paused_by', lead.info(self.root))
        self.assertEqual(self.client.calls, [])

    def handoff_record(self):
        lead.update(self.root, lambda g: g.update(generation=1, handoff=dict(outgoing=str(self.root),
                    incoming=str(self.helper), generation=1, state='landing', words='', at='now')))

    def test_handoff_requires_fresh_native_stop_including_foreign_goal(self):
        self.handoff_record()
        for state in ('active', 'paused'):
            self.client.goals[self.tid] = dict(objective='Personal', status=state, createdAt=55)
            with patch.object(console, 'running', return_value=False), patch.object(lead, 'clean', return_value=True), \
                    patch.object(lead, 'finish_handoff') as finish:
                result = continuation.handoff(self.root)
                self.assertEqual(result, state == 'paused')
                self.assertEqual(finish.called, state == 'paused')
        self.assertEqual(self.client.setters(), [])

    def test_handoff_drains_owned_active_goal_and_waits_for_idle_clean_workspace(self):
        self.own()
        self.handoff_record()
        with patch.object(console, 'running', return_value=True), patch.object(console, 'snapshot', return_value={'state': 'working'}), \
                patch.object(console, 'drafting', return_value=False), patch.object(console, 'attached', return_value=False), \
                patch.object(lead, 'clean', return_value=True), patch.object(lead, 'finish_handoff') as finish:
            self.assertFalse(continuation.handoff(self.root))
            self.assertEqual(self.client.goals[self.tid]['status'], 'paused')
            finish.assert_not_called()
        with patch.object(console, 'running', return_value=False), patch.object(lead, 'clean', return_value=False), \
                patch.object(lead, 'finish_handoff') as finish:
            self.assertFalse(continuation.handoff(self.root))
            finish.assert_not_called()
        with patch.object(console, 'running', return_value=False), patch.object(lead, 'clean', return_value=True), \
                patch.object(lead, 'finish_handoff') as finish:
            self.assertTrue(continuation.handoff(self.root))
            finish.assert_called_once_with(self.root, 1)
        self.assertEqual(len(self.client.setters()), 1)

    def test_handoff_cannot_use_stale_paused_receipt_when_socket_or_session_missing(self):
        self.own('paused', paused_by='lead handoff')
        self.handoff_record()
        self.socket.unlink()
        with patch.object(lead, 'finish_handoff') as finish:
            self.assertFalse(continuation.handoff(self.root))
            finish.assert_not_called()
            self.socket.touch()
            context.file(self.root, 'context-session.json').unlink()
            with patch.object(context, 'session', return_value=None):
                self.assertFalse(continuation.handoff(self.root))
            finish.assert_not_called()

    def test_handoff_from_a_console_colony_never_controlled_waits_only_on_idle_and_clean(self):
        # Nov 24: an outgoing Codex lead ran without the control socket, so colony had set it no goal, and its
        # handoff waited for ever on a stop no one could confirm
        self.handoff_record()
        self.socket.unlink()
        with patch.object(console, 'running', return_value=True), patch.object(console, 'snapshot', return_value={'state': 'working'}), \
                patch.object(lead, 'clean', return_value=True), patch.object(lead, 'finish_handoff') as finish:
            self.assertFalse(continuation.handoff(self.root))
            finish.assert_not_called()
        with patch.object(console, 'running', return_value=False), patch.object(lead, 'clean', return_value=True), \
                patch.object(lead, 'finish_handoff') as finish:
            self.assertTrue(continuation.handoff(self.root))
            finish.assert_called_once_with(self.root, 1)

    def test_handoff_blocks_unconfirmed_pause(self):
        self.own()
        self.handoff_record()
        self.client.reject = True
        with patch.object(lead, 'finish_handoff') as finish:
            self.assertFalse(continuation.handoff(self.root))
            self.client.reject = False
            self.assertFalse(continuation.handoff(self.root))
            finish.assert_not_called()
        self.client.goals[self.tid]['status'] = 'paused'
        with patch.object(console, 'running', return_value=False), patch.object(lead, 'clean', return_value=True), \
                patch.object(lead, 'finish_handoff') as finish:
            self.assertTrue(continuation.handoff(self.root))
            finish.assert_called_once_with(self.root, 1)


# ---------------------------------------------------------------- work a network drop stopped (recovery.py)
# Lines trimmed from real transcripts: their shapes and error strings as the programs wrote them, nothing else of
# the conversations. Claude Code's are holo-emitter's, 2026-10-07, when the network dropped at night.

def when(at):
    return time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(at)) + '.000Z'


EAI_AGAIN = "Can't reach the API server — check your internet or DNS (EAI_AGAIN)"


def cc_reply(at):
    return dict(parentUuid='p', isSidechain=False, type='assistant', uuid=f'reply-{at}', timestamp=when(at),
                message=dict(model='claude-opus-5-5', role='assistant', type='message', stop_reason='tool_use',
                             content=[dict(type='text', text='Running the checks.')]))


def cc_error(at, text='API Error: ' + EAI_AGAIN):
    """A turn's end once Claude Code's retries gave up."""
    return dict(parentUuid='p', isSidechain=False, type='assistant', uuid=f'error-{at}', timestamp=when(at),
                message=dict(model='<synthetic>', role='assistant', type='message', stop_reason='stop_sequence',
                             stop_sequence='', content=[dict(type='text', text=text)]),
                error='server_error', isApiErrorMessage=True)


def cc_report(at, task, name, status='failed',
              error=f'Agent terminated early due to an API error: API Error: {EAI_AGAIN} (error type server_error)'):
    """A background helper's report to its agent."""
    summary = f'Agent "{name}" failed: {error}' if status == 'failed' else f'Agent "{name}" finished'
    content = (f'<task-notification>\n<task-id>{task}</task-id>\n<tool-use-id>toolu_01</tool-use-id>\n'
               f'<output-file>/tmp/tasks/{task}.output</output-file>\n<status>{status}</status>\n<summary>{summary}'
               '</summary>\n<note>A task-notification fires each time this agent stops with no live background children '
               'of its own. The user can send it another message and resume it, so the same task-id may notify more '
               'than once.</note>\n<result>Checking the setup first.</result>\n</task-notification>')
    return dict(parentUuid='p', isSidechain=False, type='user', uuid=f'report-{task}-{at}', timestamp=when(at),
                message=dict(role='user', content=content), promptSource='system',
                origin=dict(kind='task-notification', producer='session-task'))


def cc_typed(at, text='Continue'):
    return dict(parentUuid='p', isSidechain=False, type='user', uuid=f'typed-{at}', timestamp=when(at),
                message=dict(role='user', content=text), origin=dict(kind='human'))


def cc_end(at, ms=372355):
    return dict(type='system', subtype='turn_duration', durationMs=ms, timestamp=when(at), uuid=f'end-{at}')


def night(t):
    """The drop, as it went (its times shifted to end at t): the agent at work, four helpers fail one by one, and its
    turn and each turn their reports start end on the same error after six minutes of retries."""
    return [cc_reply(t - 1249), dict(type='queue-operation', operation='enqueue', timestamp=when(t - 805)),
            cc_error(t - 758), cc_end(t - 758, 3442699),
            cc_report(t - 757, 'a1dc2f44ba8931af3', 'Street package'),
            cc_error(t - 372), cc_end(t - 372),
            cc_report(t - 372, 'a8f969af25cef90bc', 'Texture worker'),
            cc_report(t - 372, 'ae66e2e223efd43aa', 'Hillside'),
            cc_report(t - 371, 'a567ab2df35234e64', 'Checks'),
            cc_error(t), cc_end(t)]


# Codex's: Bookflow's, 2026-09-06, a helper lost to "Selected model is at capacity". No Codex session here has met a
# network drop, so where one is needed its error is Codex 0.162's own words for it.
STREAM = 'stream disconnected before completion: error sending request for url (https://chatgpt.com/backend-api/codex/responses)'
CAPACITY = 'Selected model is at capacity. Please try a different model.'
HELPER = '01a074a0-516b-79f0-b0d8-b06065e71aa0'
REACHABLE = recovery.reachable                  # the real check: the tests below stand in for it


def cx(at, kind, **payload):
    return dict(timestamp=when(at), type=kind, payload=payload)


def cx_wait(at):
    return cx(at, 'response_item', type='function_call', name='wait', arguments=json.dumps(dict(ids=[HELPER])), call_id='call_1')


def cx_lost(at, error=STREAM):
    return cx(at, 'event_msg', type='item_completed', thread_id='01a0703a-2359-7951-b2a1-8e057c42085e',
              item=dict(type='CollabAgentToolCall', id='exec-9c71684b-0951-4fc3-9c4f-6319e1c191e9', tool='wait',
                        status='failed', sender_thread_id='01a0703a-2359-7951-b2a1-8e057c42085e',
                        receiver_thread_ids=[HELPER], receiver_agents=[dict(thread_id=HELPER, agent_nickname='Hilbert')],
                        agents_states={HELPER: dict(errored=error)}))


def cx_end(at, error=STREAM, kind='response_stream_disconnected'):
    return cx(at, 'event_msg', type='task_complete', turn_id='01a07593-4a81-7610-8fb4-bcb9436a580c',
              last_agent_message=None, error=dict(message=error, codex_error_info=kind) if error else None)


class RecoveryTest(unittest.TestCase):
    """No console, network or model is touched: the screen, the typing and the network check are stand-ins."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='colony-recovery-')
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.root, self.transcript = base / 'project', base / 'session.jsonl'
        (self.root / '.board').mkdir(parents=True)
        env = patch.dict(os.environ, COLONY_BOARD_HOME=str(base / 'board'))
        env.start()
        self.addCleanup(env.stop)
        board.save_registry(dict(projects=[str(self.root)], roots=[], settings=dict(messaging=False)))
        atomic_json(context.file(self.root, 'context-session.json'), dict(provider='claude', id='s1', path=str(self.transcript)))
        self.state, self.draft, self.online, self.typed = 'idle', False, True, []
        for target, name, value in ((console, 'snapshot', lambda root, lines=6, name=None: dict(state=self.state, lines=[])),
                                    (console, 'drafting', lambda name: self.draft),
                                    (console, 'type_into', lambda name, text: self.typed.append(text) or True),
                                    (recovery, 'reachable', lambda host: self.online)):
            p = patch.object(target, name, side_effect=value)
            p.start()
            self.addCleanup(p.stop)
        recovery._scans.clear()

    def write(self, entries, path=None):
        Path(path or self.transcript).write_text(''.join(json.dumps(e) + '\n' for e in entries))

    def test_claude_code_reads_what_the_drop_stopped_from_its_transcript(self):
        t = 1791361623.0                              # 2026-10-07T08:27:03Z, its last turn's end
        self.write(night(t))
        found = providers.get('claude').network_stop(self.transcript)
        self.assertEqual((found['key'], found['at'], found['error'], found['ok_at']), (f'error-{t}', t, EAI_AGAIN, t - 1249))
        self.assertEqual([(h['id'], h['name'], h['at']) for h in found['helpers']],
                         [('a1dc2f44ba8931af3', 'Street package', t - 757), ('a8f969af25cef90bc', 'Texture worker', t - 372),
                          ('ae66e2e223efd43aa', 'Hillside', t - 372), ('a567ab2df35234e64', 'Checks', t - 371)])
        self.write([cc_reply(t - 9), cc_report(t - 8, 'a1', 'Street package',
                                               error='Agent terminated early due to an API error: API Error: 400 prompt is too long'),
                    cc_error(t, 'API Error: The response stopped arriving. The response above may be incomplete.')])
        found = providers.get('claude').network_stop(self.transcript)
        self.assertEqual((found['error'], found['helpers']),
                         ('The response stopped arriving. The response above may be incomplete.', []),
                         'a reply cut off mid-stream is a stop; a helper stopped by something else is not lost to it')

    def test_claude_code_sees_no_stop_where_the_network_did_not_end_the_last_turn(self):
        t = 1791361623.0
        cases = {'a helper that ended normally': [cc_reply(t - 9), cc_report(t - 8, 'a1', 'Hillside', status='completed'), cc_reply(t)],
                 'a turn that ended well after the drop': night(t - 60) + [cc_typed(t - 50), cc_reply(t)],
                 'a turn begun since, still under way': night(t - 60) + [cc_typed(t)],
                 'a server error, not the network': [cc_reply(t - 9), cc_error(t, 'API Error: 529 Overloaded')],
                 'a sign-in that ran out': [cc_reply(t - 9), cc_error(t, 'API Error: 401 Invalid authentication credentials')]}
        for case, entries in cases.items():
            self.write(entries)
            self.assertIsNone(providers.get('claude').network_stop(self.transcript), case)

    def test_codex_reads_the_same_from_its_rollout(self):
        t, codex = 1788681814.0, providers.get('codex')     # 2026-09-06T08:03:34Z, the real turn's end
        self.write([cx(t - 300, 'event_msg', type='task_started', turn_id='t1'), cx_wait(t - 120), cx_lost(t - 60), cx_end(t)])
        found = codex.network_stop(self.transcript)
        self.assertEqual((found['key'], found['error'], found['ok_at']), ('01a07593-4a81-7610-8fb4-bcb9436a580c', STREAM, t - 120))
        self.assertEqual([(h['id'], h['name']) for h in found['helpers']], [(HELPER, 'Hilbert')])
        self.write([cx_wait(t - 120), cx_lost(t - 60, "You've hit your usage limit."), cx_end(t)])
        self.assertEqual(codex.network_stop(self.transcript)['helpers'], [], 'a helper at a usage limit waits for the safe pause')
        cases = {'the real loss, to capacity rather than the network': [cx_wait(t - 120), cx_lost(t - 60, CAPACITY),
                                                                         cx_end(t, CAPACITY, 'server_overloaded')],
                 'a turn that ended well': [cx_wait(t - 120), cx_end(t, None)],
                 'a turn under way': [cx_wait(t - 120), cx_end(t - 60), cx(t, 'event_msg', type='task_started', turn_id='t2')]}
        for case, entries in cases.items():
            self.write(entries)
            self.assertIsNone(codex.network_stop(self.transcript), case)

    def test_an_idle_console_is_nudged_once_the_network_is_back_and_once_only(self):
        self.write(night(time.time() - 600))
        self.online = False
        self.assertIsNone(recovery.tick(self.root), 'the network still down: a nudge now would only fail again')
        self.online = True
        text = recovery.tick(self.root)
        first = recovery.stop(self.root)['helpers'][0]['at']
        self.assertEqual(text, f'[colony] 4 helpers stopped on a network error at {hours.at_clock(first)}: Street package '
                               '(a1dc2f44ba8931af3); Texture worker (a8f969af25cef90bc); Hillside (ae66e2e223efd43aa); '
                               'Checks (a567ab2df35234e64). The network is back: resume or relaunch them and carry on.')
        self.assertEqual(self.typed, [text])
        recovery._scans.clear()                       # the board restarted
        self.assertIsNone(recovery.tick(self.root))
        self.assertEqual(self.typed, [text], 'once per loss, across restarts')

    def test_no_nudge_while_busy_typed_into_asked_paused_or_just_stopped(self):
        self.write(night(time.time() - 30))
        self.assertIsNone(recovery.tick(self.root), 'just stopped: a person at the console has the first move')
        self.write(night(time.time() - 600))
        self.state = 'working'
        self.assertIsNone(recovery.tick(self.root), 'busy')
        self.state, self.draft = 'idle', True
        self.assertIsNone(recovery.tick(self.root), 'the person is typing there')
        self.draft = False
        board.record_ask(self.root, 'k1', 'Which of the two layouts do you want?')
        self.assertIsNone(recovery.tick(self.root), 'its turn ended on a question to the person')
        board.answer_asks(self.root, 'in the console')
        progress.pause(self.root, True)
        self.assertIsNone(recovery.tick(self.root), 'the person paused it')
        progress.pause(self.root, False)
        paused = board.home() / 'usage' / 'paused.json'
        paused.parent.mkdir(parents=True, exist_ok=True)
        paused.write_text(json.dumps({str(self.root): dict(provider='claude', window='weekly', resets_at=None)}))
        self.assertIsNone(recovery.tick(self.root), 'the safe pause holds it')
        paused.unlink()
        self.assertEqual(self.typed, [])
        self.assertTrue(recovery.tick(self.root))

    def test_no_nudge_for_helpers_that_ended_normally(self):
        now = time.time()
        self.write([cc_reply(now - 900), cc_report(now - 800, 'ae66e2e223efd43aa', 'Hillside', status='completed'),
                    cc_reply(now - 700)])
        self.assertIsNone(recovery.tick(self.root))
        self.assertEqual(self.typed, [])

    def test_a_nudge_the_network_stops_again_waits_longer_each_time(self):
        now = time.time()
        entries = night(now - 900)
        self.write(entries)
        self.assertIn('4 helpers', recovery.tick(self.root))

        def again(rewind, reply=False):
            entries.extend([cc_typed(now - 300, self.typed[-1])] + ([cc_reply(now - 290)] if reply else [])
                           + [cc_error(now - 200 + len(entries))])
            self.write(entries)
            rows = recovery.records()
            rows[str(self.root)]['at'] -= rewind      # as if the last nudge was that long ago
            (board.home() / 'recovery.json').write_text(json.dumps(rows))
            return recovery.tick(self.root)
        self.assertIsNone(again(0), 'its turn stopped too, with no reply: it waits before the next')
        text = again(recovery.RETRY)
        self.assertTrue(text.startswith('[colony] Your turn stopped on a network error at '), 'the helpers are named once')
        self.assertTrue(text.endswith(f'({EAI_AGAIN}). The network is back: carry on where you were.'))
        self.assertIsNone(again(recovery.RETRY), 'twice stopped: the wait has doubled')
        self.assertTrue(again(recovery.RETRY))
        self.assertIsNone(again(400), 'three times: it waits twenty minutes now')
        self.assertTrue(again(400, reply=True), 'a reply since the last nudge: the waits start over')

    def test_the_watcher_resumes_work_on_every_pass(self):
        # This checks dispatch within one pass. Unrelated background writers must not outlive its temporary board.
        with patch.object(recovery, 'tick_all') as resumed, patch.object(vision, 'observe_all'), \
                patch.object(continuation, 'tick_all'), patch.object(context, 'tick_all'), \
                patch.object(monitor.Watcher, 'mail'), patch.object(monitor.Watcher, 'models'), \
                patch.object(monitor.Watcher, 'usage'), patch.object(monitor.Watcher, 'current'), \
                patch.object(monitor.Watcher, 'events'), patch.object(monitor.Watcher, 'maintain'), \
                patch.object(monitor.Watcher, 'signin'), patch('colony.tokens.update'):
            monitor.Watcher().tick()
            resumed.assert_called_once_with()

    def test_the_network_check_runs_apart_and_counts_the_network_down_until_it_answers(self):
        tried, answer = [], threading.Event()

        class Connection:
            def close(self):
                pass

        def connect(address, timeout):
            answer.wait(5)                            # a network slow to answer
            tried.append(address)
            return Connection()

        def settled(host):
            for _ in range(500):
                if not recovery._probes[host]['busy']:
                    return True
                time.sleep(0.01)
        recovery._probes.clear()
        with patch.object(recovery.socket, 'create_connection', side_effect=connect):
            self.assertFalse(REACHABLE('api.example'), 'not known yet: counted down, and the watcher did not wait')
            answer.set()
            self.assertTrue(settled('api.example'))
            self.assertTrue(REACHABLE('api.example'))
            self.assertTrue(REACHABLE('api.example'))
        self.assertEqual(tried, [('api.example', 443)], 'tried once a minute at most, never each tick')
        recovery._probes['api.example']['at'] -= recovery.PROBE          # a minute on: due again
        with patch.object(recovery.socket, 'create_connection', side_effect=OSError('down')):
            REACHABLE('api.example')
            self.assertTrue(settled('api.example'))
            self.assertFalse(REACHABLE('api.example'))
        recovery._probes.clear()


# ---------------------------------------------------------------- a console frozen mid-work (recovery.py)
# Working lines as each program shows them: Claude Code's from colony's own console, 2026-10-18; Codex's from its
# classify docstring.

CLAUDE_WORKING = "● Running the checks.\n\n✶ Flowing… ({} · ↓ 1.7k tokens)\n\n────────────\n❯ \n────────────\n"


# Codex 0.163.0's, from colony's colony-codex console, 2026-10-18, and colony-codex's review reproduction: a finished
# reply quoting a working line (/home/k/.config/colony/reviews/2026-10-18-r87-completed-codex-screen.txt).
CODEX_WORKING = ("  Worked for 7m 51s • 2:51 AM\n\n› [colony] You have mail from another project in the colony.\n\n"
                 "• Working ({} • esc to interrupt)\n\n\n› Ask Codex to do anything\n\n  GPT-6.1-Sol max · ~/Projects/x\n")
CODEX_QUOTED = ("› Show the recorded display example.\n\n\n• An example of the old status display:\n\n"
                "  • Working (5m 12s • esc to interrupt)\n\n  The operation has finished.\n\n\n"
                "  Worked for <1s • 02:50\n\n› Ask Codex to do anything\n\n  GPT-6.1-Sol default · /tmp/work\n")


class RestartTest(unittest.TestCase):
    """The machine restarting: no console, boot or systemd is touched; each is a stand-in."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='colony-restart-')
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.roots = [base / n for n in ('busy', 'quiet', 'gone')]
        for r in self.roots:
            (r / '.board').mkdir(parents=True)
        env = patch.dict(os.environ, COLONY_BOARD_HOME=str(base / 'board'), XDG_CONFIG_HOME=str(base / 'config'))
        env.start()
        self.addCleanup(env.stop)
        board.save_registry(dict(projects=[str(r) for r in self.roots], roots=[], settings=dict(messaging=False)))
        self.boot, self.running, self.state, self.room = 'b1', set(), 'idle', True
        self.started, self.typed = [], []
        names = {console.session_name(r): r for r in self.roots}
        for target, name, value in ((recovery, '_boot', lambda: self.boot),
                                    (console, 'running', lambda name: names.get(name) in self.running),
                                    (console, 'ensure', lambda root, *a, **k: self.started.append(root) or self.running.add(root)),
                                    (console, 'room', lambda: self.room), (console, 'age', lambda name: 60),
                                    (console, 'snapshot', lambda root, lines=6, name=None: dict(state=self.state, lines=[])),
                                    (console, 'drafting', lambda name: False),
                                    (console, 'type_into', lambda name, text: self.typed.append((names[name], text)) or True)):
            p = patch.object(target, name, side_effect=value)
            p.start()
            self.addCleanup(p.stop)

    def test_after_a_restart_each_console_comes_back_one_at_a_time_and_those_mid_work_are_told_to_carry_on(self):
        # the person: "if the system is restarted, I want colony to automatically load", "and ... projects to
        # continue, which is probably just a gentle message nudge to the project"
        busy, quiet, gone = self.roots
        self.running = {busy, quiet}
        t = time.time()                                       # working.json is stamped with the clock
        board.working_now([busy])
        recovery.rebooted(t)
        self.assertEqual(json.loads((board.home() / 'boot.json').read_text())['running'], sorted([str(busy), str(quiet)]))
        self.running, self.boot = set(), 'b2'                    # the machine restarts: every console ended with it
        board.save_registry(dict(board.registry(), projects=[str(busy), str(quiet)]))   # one left the board since
        recovery.rebooted(t + 600)
        self.assertEqual(len(self.started), 1, 'one at a time')
        recovery.rebooted(t + 630)
        self.assertEqual(len(self.started), 1, 'a minute apart')
        self.room = False
        recovery.rebooted(t + 700)
        self.assertEqual(len(self.started), 1, 'and only with memory to spare')
        self.room = True
        recovery.rebooted(t + 760)
        self.assertEqual(sorted(map(str, self.started)), sorted([str(busy), str(quiet)]), 'each that was running, not one gone')
        self.assertEqual([r for r, _ in self.typed], [busy], 'the one at work is told; the idle one comes back idle')
        self.assertIn('This machine restarted', self.typed[0][1])
        self.assertIn('carry on where you were', self.typed[0][1])
        for k in range(5):
            recovery.rebooted(t + 800 + 60 * k)
        self.assertEqual(len(self.typed), 1, 'once')
        self.assertEqual(len(self.started), 2)

    def test_one_that_marked_its_own_work_as_waiting_is_still_told_and_one_the_person_paused_is_not(self):
        own, theirs, _ = self.roots
        self.running, t = {own, theirs}, time.time()
        board.working_now([own, theirs])
        recovery.rebooted(t)
        self.running, self.boot = set(), 'b2'
        holds = {own: {'paused': True, 'paused_by': {'by': 'own', 'why': 'the restart'}}, theirs: {'paused': True}}
        with patch.object(recovery.lead, 'info', side_effect=lambda r: holds.get(Path(r), {})):
            for k in range(4):
                recovery.rebooted(t + 600 + 70 * k)
        self.assertEqual([r for r, _ in self.typed], [own])

    def test_one_still_working_is_told_once_it_is_back_at_its_prompt_and_not_hours_later(self):
        busy = self.roots[0]
        self.running, t = {busy}, time.time()
        board.working_now([busy])
        recovery.rebooted(t)
        self.running, self.boot, self.state = set(), 'b2', 'working'
        recovery.rebooted(t + 600)
        self.assertEqual(self.typed, [], 'not over its own turn')
        self.state = 'idle'
        recovery.rebooted(t + 600 + recovery.TELL_FOR + 1)
        self.assertEqual(self.typed, [], 'past the window, the word is dropped')

    def test_a_restart_parks_each_project_in_turn_and_goes_once_all_are_clear_or_at_the_hour(self):
        # the person: "an option to restart from a colony function, not from an agent, but token free, which does a bit
        # of a round Robin request to notify projects, and to ask projects to inform a response that restart is OK ...
        # if it doesn't get parked within the next hour that it will force a restart"
        from colony import chat, lingering, machine
        busy, quiet, other = self.roots
        self.running, states, powered, told = {busy, quiet, other}, {busy: 'working', quiet: 'idle', other: 'working'}, [], []
        with patch.object(console, 'snapshot', side_effect=lambda root, lines=6, name=None: dict(state=states[root], lines=[])), \
                patch.object(board, 'at_rest', return_value=True), patch.object(chat, 'helpers', return_value=[]), \
                patch.object(lingering, 'commands', return_value=[]), \
                patch.object(machine, '_power', side_effect=lambda mode: powered.append(mode)):
            t = time.time()
            machine.start(now=t)
            self.assertEqual(machine.tick(t), f'asked {busy.name} to park', 'the idle one is clear unasked; the first at work asked')
            self.assertEqual([r for r, _ in self.typed], [busy], 'typed, so it reads it within its turn')
            nid = machine.state()['asked'][str(busy)]
            self.assertIn(f'colony noted {nid} "parked: where things stand"', self.typed[0][1])
            self.assertIn('by ' + machine.clock(t + machine.WITHIN) + ' at the latest', self.typed[0][1])
            self.assertTrue(next(n for n in board.notes(busy) if n['id'] == nid)['delivered_at'], 'not handed over twice')
            machine.tick(t + 30)
            self.assertEqual(len(self.typed), 1, 'the next a minute later')
            machine.tick(t + machine.EVERY)
            self.assertEqual([r for r, _ in self.typed], [busy, other], 'round robin')
            self.assertEqual(machine.line(), 'Restart by ' + machine.clock(t + machine.WITHIN)
                             + ' · 1 of 3 projects ready')
            board.append(busy, 'notes.jsonl', {'type': 'addressed', 'of': nid, 'at': board.now(), 'text': 'parked: R4 committed'})
            states[other] = 'idle'                                  # its turn ended, nothing left running
            for k in range(1, 4):
                machine.tick(t + machine.EVERY + 60 * k)
            self.assertEqual(powered, ['restart'], 'all clear: it goes')
            # at the hour, it goes regardless
            powered.clear(); states[other] = 'working'
            machine.start(now=t)
            for k in range(3):
                machine.tick(t + machine.EVERY * k)
            self.assertEqual(powered, [])
            machine.tick(t + machine.WITHIN)
            self.assertEqual(powered, ['restart'])

    def test_the_weekly_restart_waits_for_a_morning_with_a_gap_and_cuts_nothing_off(self):
        from colony import chat, cores, lingering, machine
        busy, quiet, _ = self.roots
        self.running, states, powered = {busy, quiet}, {busy: 'working', quiet: 'idle'}, []
        monday = time.mktime((2027, 1, 4, 6, 0, 0, 0, 0, -1))
        day, held, boot = 86400, [], [monday - 40 * 86400]
        with patch.object(console, 'snapshot', side_effect=lambda root, lines=6, name=None: dict(state=states[root], lines=[])), \
                patch.object(board, 'at_rest', return_value=True), patch.object(chat, 'helpers', return_value=[]), \
                patch.object(lingering, 'commands', return_value=[]), patch.object(cores, 'held', side_effect=lambda: held), \
                patch.object(machine, '_booted', side_effect=lambda: boot[0]), \
                patch.object(machine, '_power', side_effect=lambda mode: powered.append(mode)):
            self.assertIsNone(machine.tick(monday), 'off unless the person turns it on')
            board.set_setting('restart_weekly', 'on')
            boot[0] = monday - day
            self.assertIsNone(machine.tick(monday), 'restarted the day before: this week needs none')
            boot[0] = monday - 40 * day
            self.assertIsNone(machine.tick(monday - 3600), 'too early')
            self.assertIsNone(machine.tick(monday + 6 * 3600), 'not in the day')
            held[:] = [(1, dict(pid=1, label='full run', at=monday - 7200))]
            self.assertIsNone(machine.tick(monday))
            self.assertEqual(self.typed, [], 'a long run is waited out with no one asked')
            held[:] = [(1, dict(pid=1, label='short', at=monday - 60))]
            self.assertEqual(machine.tick(monday), "the week's restart began")
            machine.tick(monday + 1)
            nid = machine.state()['asked'][str(busy)]
            self.assertIn('cuts nothing off', self.typed[-1][1])
            self.assertTrue(board._MACHINE_PARK.match(self.typed[-1][1]), 'shown in Chat as a restart, not as the person')
            board.append(busy, 'notes.jsonl', {'type': 'addressed', 'of': nid, 'at': board.now(), 'text': 'wait: full run, until noon'})
            self.assertEqual(machine.tick(monday + 60), 'called off')
            self.assertIn('another morning', board.notes(busy)[-1]['text'])
            self.assertFalse(board.notes(busy)[-1].get('quiet'), 'one that parked is woken to carry on')
            self.assertIsNone(machine.tick(monday + 120), 'once a morning')
            # Tuesday: never at the hour regardless, as the person's own is
            held.clear()
            self.assertEqual(machine.tick(monday + day), "the week's restart began")
            machine.tick(monday + day + 1)
            self.assertEqual(machine.tick(monday + day + machine.WITHIN), 'called off')
            self.assertEqual(powered, [])
            # Wednesday: all clear
            states[busy] = 'idle'
            machine.tick(monday + 2 * day)
            machine.tick(monday + 2 * day + 1)
            self.assertEqual(powered, ['restart'])
            boot[0] = monday + 2 * day + 60
            self.assertIsNone(machine.tick(monday + 3 * day), 'done for the week')
            # a week with no gap is said once, at its end
            boot[0] = monday - 40 * day
            sunday = monday + 6 * day + 3 * 3600
            machine.tick(sunday); machine.tick(sunday + 60)
            self.assertEqual(sum('found no morning' in n['text'] for n in board.notices()), 1)

    def test_a_restart_cancelled_lets_those_asked_carry_on_and_one_that_cant_go_tells_the_person(self):
        from colony import chat, lingering, machine
        busy = self.roots[0]
        self.running = {busy}
        with patch.object(console, 'snapshot', return_value=dict(state='working', lines=[])), \
                patch.object(board, 'at_rest', return_value=True), patch.object(chat, 'helpers', return_value=[]), \
                patch.object(lingering, 'commands', return_value=[]):
            t = time.time()
            machine.start(now=t)
            machine.tick(t)
            machine.cancel()
            self.assertIsNone(machine.state())
            self.assertIn('cancelled the machine', board.notes(busy)[-1]['text'])
            with patch.object(machine, '_power', return_value='Access denied'):
                machine.start(off=True, now=t)
                self.assertEqual(machine.line(), 'Shutdown by ' + machine.clock(t + machine.WITHIN)
                                 + ' · 0 of 1 project ready')
                machine.tick(t + machine.WITHIN)
            told = [n['text'] for n in board.notices()]
            self.assertIn("couldn't shut down the computer (Access denied)", told[0], 'the person is told on the board')
            self.assertIn("shut down manually", told[0])
            self.assertNotIn("reboot", told[0])
            self.assertIn('Access denied', machine.line())

    def test_colony_can_start_with_the_machine_as_a_systemd_user_service(self):
        from colony import autostart
        calls = []
        ok = lambda *a: calls.append(a) or subprocess.CompletedProcess(a, 0, 'enabled', '')
        with patch.object(autostart, 'available', return_value=True), patch.object(autostart, '_systemctl', side_effect=ok), \
                patch.object(autostart, 'lingers', return_value=True), \
                patch.object(autostart, 'search_path', return_value='/home/k/.local/bin:/usr/bin'):
            self.assertEqual(autostart.turn(True), 'colony starts with the machine')
            unit = autostart.path().read_text()
            self.assertIn('ExecStart=' + sys.executable + ' -m colony board', unit, 'the board, on the port it had')
            self.assertIn('Environment="PATH=/home/k/.local/bin:/usr/bin"', unit, 'where claude and codex are found')
            self.assertIn('KillMode=process', unit, 'stopping the service ends no console')
            self.assertIn('WantedBy=default.target', unit)
            self.assertIn(('enable', autostart.unit_name()), calls)
            self.assertNotEqual(autostart.unit_name(), 'colony.service', "a test's board never touches the person's")
            self.assertTrue(autostart.on())
            # Dec 27, 2026: a stray kill ended the board while its service read as active; a look each minute starts it
            self.assertTrue(autostart.keeping())
            look = (autostart.path().parent / autostart.keeper('service')).read_text()
            self.assertIn('systemctl --user restart ' + autostart.unit_name(), look)
            self.assertIn(('enable', '--now', autostart.keeper('timer')), calls)
            line = look.split('ExecStart=/bin/sh -c "')[1].rstrip().removesuffix('"').replace('sleep 20', 'true')
            line = line.replace('systemctl --user restart', 'echo starts')
            starts = lambda up: 'starts' in subprocess.run(['sh', '-c', f'tmux() {{ {up}; }}; ' + line],
                                                           capture_output=True, text=True).stdout
            self.assertFalse(starts('true'), 'the board is up')
            self.assertTrue(starts('false'), 'gone unasked')
            board.stopped_path().write_text('now')
            self.assertFalse(starts('false'), 'colony stop ended it')
            board.stopped_path().unlink()
            self.assertEqual(autostart.turn(False), 'colony no longer starts with the machine')
            self.assertFalse(autostart.path().exists())
            self.assertFalse(autostart.keeping())
            self.assertIn(('disable', autostart.unit_name()), calls)
        with patch.object(autostart, 'available', return_value=False):
            with self.assertRaises(ValueError):
                board.set_setting('autostart', 'on')


class FrozenTest(unittest.TestCase):
    """No console is touched: the screen, its process, the restart, the typing and the monitor are stand-ins."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='colony-frozen-')
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.root = base / 'project'
        (self.root / '.board').mkdir(parents=True)
        env = patch.dict(os.environ, COLONY_BOARD_HOME=str(base / 'board'))
        env.start()
        self.addCleanup(env.stop)
        board.save_registry(dict(projects=[str(self.root)], roots=[], settings=dict(messaging=False)))
        self.screen, self.process, self.state, self.draft = CLAUDE_WORKING.format('4m 12s'), ('41', '900'), 'working', False
        self.restarted, self.typed, self.talk = [], [], ('c1', (4096, 1))
        for target, name, value in ((console, 'screen', lambda name: self.screen),
                                    (recovery, '_conversation', lambda root: self.talk),
                                    (recovery, '_process', lambda name: self.process),
                                    (console, 'reload', lambda root, name=None, label=None: self.restarted.append(root)),
                                    (console, 'snapshot', lambda root, lines=6, name=None: dict(state=self.state, lines=[])),
                                    (console, 'drafting', lambda name: self.draft),
                                    (console, 'type_into', lambda name, text: self.typed.append(text) or True)):
            p = patch.object(target, name, side_effect=value)
            p.start()
            self.addCleanup(p.stop)
        recovery._timers.clear()

    def beat(self, at):
        return recovery.frozen(self.root, now=at)

    def test_each_program_shows_its_timer(self):
        self.assertEqual(providers.get('claude').elapsed(CLAUDE_WORKING.format('1h 2m 5s')), '1h 2m 5s')
        self.assertIsNone(providers.get('claude').elapsed("✻ Worked for 3s\n\n────────────\n❯ \n────────────\n"),
                          'a finished turn')
        self.assertEqual(providers.get('codex').elapsed(CODEX_WORKING.format('5m 12s')), '5m 12s')
        self.assertIsNone(providers.get('codex').elapsed("› Ask Codex to do anything\n"))
        self.assertIsNone(providers.get('codex').elapsed(CODEX_QUOTED), 'the words quoted in a finished reply')

    def test_a_timer_standing_still_for_fifteen_minutes_restarts_it_and_it_is_told_to_carry_on(self):
        t = 1791361623.0
        self.assertIsNone(self.beat(t))
        self.assertIsNone(self.beat(t + recovery.FROZEN - 1), 'not yet fifteen minutes')
        self.assertEqual(self.beat(t + recovery.FROZEN), 'restarted')
        self.assertEqual(self.restarted, [self.root])
        self.state = 'working'
        self.assertIsNone(self.beat(t + recovery.FROZEN + 5), 'still starting up: nothing typed yet')
        self.state = 'idle'
        self.assertEqual(self.beat(t + recovery.FROZEN + 10), 'told to carry on')
        self.assertIn('froze mid-work (its timer stood at 4m 12s for 15 minutes)', self.typed[0])
        self.assertIsNone(self.beat(t + recovery.FROZEN + 15))
        self.assertEqual(len(self.typed), 1, 'told once')

    def test_a_moving_timer_a_new_process_or_an_unrecognised_screen_is_left_alone(self):
        t = 1791361623.0
        for minute in range(30):                      # a long command: the timer moves on
            self.screen = CLAUDE_WORKING.format(f'{minute}m 0s')
            self.assertIsNone(self.beat(t + 60 * minute))
        self.beat(t + 1800)
        self.process = ('77', '1200')                 # the console was restarted some other way
        self.assertIsNone(self.beat(t + 1800 + recovery.FROZEN))
        self.screen = 'something colony does not recognise'
        for minute in range(60):
            self.assertIsNone(self.beat(t + 4000 + 60 * minute))
        self.assertEqual(self.restarted, [])

    def test_never_while_typed_into_or_paused(self):
        t = 1791361623.0
        self.beat(t)
        self.draft = True
        self.assertIsNone(self.beat(t + recovery.FROZEN), 'the person is typing there')
        self.draft = False
        progress.pause(self.root, True)
        self.assertIsNone(self.beat(t + recovery.FROZEN + 1), 'the person paused it')
        progress.pause(self.root, False)
        self.assertIsNone(self.beat(t + recovery.FROZEN + 2), 'a pause starts the watch over')
        self.assertEqual(self.beat(t + 2 * recovery.FROZEN + 2), 'restarted')

    def test_confirmation_resets_the_frozen_timer_even_with_its_working_line_still_visible(self):
        t = 1791361623.0
        self.beat(t)
        before = self.screen
        self.screen += "\n Bash command\n Do you want to proceed?\n ❯ 1. Yes\n   2. No"
        self.assertIsNone(self.beat(t + recovery.FROZEN))
        self.screen = before
        self.assertIsNone(self.beat(t + 2 * recovery.FROZEN), 'the timer starts over after the question')
        self.assertEqual(self.restarted, [])

    def test_restarted_it_is_told_nothing_while_paused_and_a_console_back_frozen_is_restarted_again(self):
        t = 1791361623.0
        self.beat(t)
        self.assertEqual(self.beat(t + recovery.FROZEN), 'restarted')
        progress.pause(self.root, True)
        self.state = 'idle'
        self.assertIsNone(self.beat(t + recovery.FROZEN + 10), 'the person paused it since: nothing typed')
        progress.pause(self.root, False)
        self.state = 'working'                        # back, and frozen again before it reached its prompt
        self.beat(t + recovery.FROZEN + 20)
        self.assertEqual(self.beat(t + 2 * recovery.FROZEN + 20), 'restarted', 'a pending word to it holds nothing up')
        self.assertEqual((len(self.restarted), self.typed), (2, []))

    def test_codex_stops_its_app_host_only_if_it_no_longer_answers(self):
        stopped, self.answers = [], False
        with patch.object(providers, 'of', return_value=providers.get('codex')), \
                patch.object(codex_remote, 'responsive', side_effect=lambda root: self.answers), \
                patch.object(codex_remote, 'stop_host', side_effect=lambda root: stopped.append(root) or True):
            self.screen = CODEX_WORKING.format('5m 12s')
            t = 1791361623.0
            self.beat(t)
            self.assertEqual(self.beat(t + recovery.FROZEN), 'restarted')
            self.assertEqual((stopped, self.restarted), ([self.root], [self.root]))
            self.assertIn('Whatever was running then was stopped', json.loads(recovery._frozen_path().read_text())[str(self.root)]['tell'])
            self.answers = True                       # its host answers: a quiet turn, only its screen froze
            self.beat(t + 2 * recovery.FROZEN)
            self.assertEqual(self.beat(t + 3 * recovery.FROZEN), 'restarted')
            self.assertEqual((stopped, len(self.restarted)), ([self.root], 2), 'the host and its turn are kept')
            self.assertIsNone(json.loads(recovery._frozen_path().read_text())[str(self.root)]['tell'], 'nothing to say')

    def test_a_host_whose_project_left_codex_or_the_board_is_let_go_once_idle(self):
        # 2026-10-28: KidsRPG moved to Claude Code and its host ran on for 5 days; storyroom's old Codex seat's for 4
        kept, moved, frozen = self.root, Path(self.tmp.name) / 'moved', Path(self.tmp.name) / 'frozen'
        for root in (kept, moved, frozen):
            home = codex_remote.home_for(root)
            home.mkdir(parents=True, exist_ok=True)
            atomic_json(home / 'colony-daemon.json', dict(pid=1, start='1', project=str(root)))
        drained, stopped, busy = [], [], {'moved': True}

        def drain(home):
            if home == codex_remote.home_for(frozen):
                raise OSError('it answers nothing')
            drained.append(home)
            return not busy['moved']
        with patch.object(codex_remote, 'alive', return_value=True), patch.object(codex_remote, 'drain', side_effect=drain), \
                patch.object(codex_remote, 'stop_host', side_effect=lambda root: stopped.append(Path(root)) or True):
            keep = {str(kept.resolve())}
            self.assertEqual(codex_remote.let_go(keep), [str(frozen)], 'a turn the app runs goes on: the moved one waits')
            self.assertEqual(stopped, [frozen], 'one that answers nothing is stopped')
            busy['moved'] = False
            self.assertEqual(sorted(codex_remote.let_go(keep)), sorted([str(moved), str(frozen)]))
            self.assertNotIn(codex_remote.home_for(kept), drained, 'its project still runs on Codex: kept, console or not')

    def test_a_thread_ended_in_a_system_error_is_at_rest_and_one_active_or_unknown_is_not(self):
        class Host:
            def __init__(self, states): self.states = states
            def call(self, method, params):
                if method == 'thread/loaded/list':
                    return dict(data=list(self.states))
                return dict(thread=dict(status=dict(type=self.states[params['threadId']])))
        self.assertTrue(codex_remote.idle(Host(dict(lead='idle', helper='systemError', old='notLoaded'))))
        self.assertFalse(codex_remote.idle(Host(dict(lead='idle', helper='active'))))
        self.assertFalse(codex_remote.idle(Host(dict(lead='idle', helper='somethingNew'))), 'unknown counts as running')

    def test_codex_keeps_the_hosts_of_the_projects_on_it(self):
        codex = providers.get('codex')
        with patch.object(board, 'projects', return_value=[self.root, Path(self.tmp.name) / 'claude-one']), \
                patch.object(providers, 'of', side_effect=lambda p: codex if p == self.root else providers.get('claude')), \
                patch.object(codex_remote, 'let_go', side_effect=lambda keep: sorted(keep)) as let_go:
            self.assertEqual(codex.let_go(), [str(self.root.resolve())])
        self.assertEqual(providers.get('claude').let_go(), [], 'Claude Code leaves nothing running of its own')

    def test_stop_host_ends_a_host_that_answers_nothing(self):
        import subprocess, sys
        home = codex_remote.home_for(self.root)
        home.mkdir(parents=True)
        host = subprocess.Popen([sys.executable, '-c', 'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'],
                                start_new_session=True)
        self.addCleanup(lambda: host.poll() is None and host.kill())
        time.sleep(.3)
        atomic_json(home / 'colony-daemon.json', dict(pid=host.pid, start=codex_remote.process_start(host.pid)))
        self.assertTrue(codex_remote.stop_host(self.root, timeout=1), 'it ignores TERM, so KILL ends it')
        host.wait(5)
        self.assertEqual(host.returncode, -9)

    def test_a_conversation_still_being_written_or_a_question_to_the_person_is_left_alone(self):
        t = 1791361623.0
        self.beat(t)
        self.talk = ('c1', (5120, 2))                 # its program wrote to the conversation: alive
        self.assertIsNone(self.beat(t + recovery.FROZEN))
        self.assertIsNone(self.beat(t + 2 * recovery.FROZEN - 1))
        board.record_ask(self.root, 'k1', 'Which of the two layouts do you want?')
        self.assertIsNone(self.beat(t + 2 * recovery.FROZEN), 'a question waits on the person')
        board.answer_asks(self.root, 'in the console')
        self.assertEqual(self.restarted, [])

    def test_the_word_to_carry_on_goes_only_to_the_conversation_restarted_and_within_the_hour(self):
        t = 1791361623.0
        self.beat(t)
        self.assertEqual(self.beat(t + recovery.FROZEN), 'restarted')
        self.talk, self.state = ('c2', (10, 1)), 'idle'   # another conversation took the console
        self.assertIsNone(self.beat(t + recovery.FROZEN + 10))
        self.talk = ('c1', (4096, 1))
        self.assertIsNone(self.beat(t + recovery.FROZEN + 20), 'dropped, not kept for later')
        self.state = 'working'
        self.assertEqual(self.beat(t + 2 * recovery.FROZEN + 20), 'restarted', 'frozen again')
        self.state = 'idle'
        self.assertIsNone(self.beat(t + 2 * recovery.FROZEN + 20 + 3601), 'an hour on, it is stale')
        self.assertEqual(self.typed, [])

    def test_past_three_restarts_a_day_the_person_is_told_once_instead(self):
        t = 1791361623.0
        for n in range(recovery.RESTARTS):
            start = t + n * 2000
            self.state = 'working'
            self.beat(start)
            self.assertEqual(self.beat(start + recovery.FROZEN), 'restarted')
            self.state = 'idle'
            self.beat(start + recovery.FROZEN + 10)
        start = t + recovery.RESTARTS * 2000
        self.state = 'working'
        self.beat(start)
        self.assertEqual(self.beat(start + recovery.FROZEN), 'the person told')
        self.assertEqual(len(self.restarted), recovery.RESTARTS)
        told = [n['text'] for n in board.notices()]
        self.assertEqual(len(told), 1, 'the person is told in a notice on the board')
        self.assertIn('after 3 restarts in a day', told[0])
        self.beat(start + recovery.FROZEN + 60)
        self.assertIsNone(self.beat(start + 2 * recovery.FROZEN + 60))
        self.assertEqual(len(board.notices()), 1, 'once a day')
        self.beat(t + 86400 + 10)
        self.assertEqual(self.beat(t + 86400 + 10 + recovery.FROZEN), 'restarted', 'a day on, restarts are open again')



if __name__ == '__main__':
    unittest.main()
