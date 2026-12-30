"""Same-chat refresh boundaries and recovery, with isolated provider transcripts."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import ANY, PropertyMock, patch

from colony import board, console, context, monitor, signin, tokens
from colony.codex_transfer import atomic_json


class ContextTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'project'
        (self.root / '.board').mkdir(parents=True)
        self.env = patch.dict(os.environ, COLONY_BOARD_HOME=str(Path(self.tmp.name) / 'home'),
                              COLONY_PROJECT=str(self.root), COLONY_CONSOLE=console.session_name(self.root))
        self.env.start(); self.addCleanup(self.env.stop)
        # The watcher's sign-in recheck and the usage count run on threads that outlive a test: they then read the next
        # test's home, or write into one being removed (a cleanup failure seen 2026-11-10). Each has its own tests.
        for module, name in ((signin, 'request_check'), (tokens, 'update')):
            held = patch.object(module, name); held.start(); self.addCleanup(held.stop)
        board.save_registry({'projects': [], 'settings': {'provider': 'codex', 'messaging': False}})
        self.path = self.root / 'rollout.jsonl'; self.path.touch()
        self.s = dict(provider='codex', id='exact-id', path=str(self.path))
        atomic_json(context.file(self.root, 'context-session.json'), self.s)
        self.payload = dict(session_id='exact-id', transcript_path=str(self.path), hook_event_name='PreCompact', cwd=str(self.root))
        context._cache.clear()

    def event(self, kind, payload):
        with self.path.open('a') as f:
            f.write(json.dumps(dict(type=kind, payload=payload)) + '\n')

    def message(self, role, text, phase='final_answer'):
        self.event('response_item', dict(type='message', role=role, content=[dict(type='input_text', text=text)]))
        if role == 'assistant':
            self.event('event_msg', dict(type='item_completed', item=dict(type='AgentMessage', phase=phase,
                       content=[dict(type='Text', text=text)])))

    def task(self, kind, ident='personal-turn'):
        self.event('event_msg', dict(type=kind, turn_id=ident))

    def assert_refresh_waits(self, holds=True):
        """Nothing is sent while the work is unfinished; a refresh due stays recorded through it, holding
        continuation, so the hold is in place as the turn ends (R230)."""
        from colony import continuation
        with patch.object(context, 'safe', return_value=True), patch.object(continuation, 'hold') as held, \
                patch.object(console, 'type_into') as typed:
            context.tick(self.root)
        held.assert_not_called()
        typed.assert_not_called()
        self.assertEqual(context.refreshing(self.root), holds)

    def usage(self, tokens=125_000, total=900_000):
        self.event('event_msg', dict(type='token_count', info=dict(last_token_usage=dict(total_tokens=tokens),
                     total_token_usage=dict(total_tokens=total), model_context_window=200_000)))

    def state(self, phase='ready', **kw):
        st = dict(last=time.time(), job=dict(id='1234567890abcdef', session='exact-id', phase=phase,
                  carry='Already sent the invoice; do not repeat.', written='now', asked=time.time(), **kw))
        atomic_json(context.file(self.root), st)
        return st

    def assert_topic_request(self, prompt, job):
        self.assertIn(f'[colony] Context carry-over ({job["id"]})', prompt)
        self.assertIn(f'<colony-carry id="{job["id"]}">...</colony-carry>', prompt)
        self.assertLess(prompt.index('one line per topic that ended and has not been closed'),
                        prompt.index('each still-open topic in your own words'))
        self.assertIn('what it settled or where it was parked', prompt)
        self.assertIn('where it stands and its open question', prompt)
        self.assertIn('Give open topics most of the reply', prompt)
        self.assertIn('2,500 UTF-8 bytes for open topics and 2,500 for closing lines', prompt)

    def test_exact_tail_excludes_tools_and_maintenance_and_preserves_whitespace(self):
        self.message('user', '<environment_context>setup</environment_context>')
        self.message('user', '  Original\n\nΩ  text. ')
        self.event('response_item', dict(type='function_call_output', output='huge tool output'))
        self.message('assistant', '  Answer\nverbatim ')
        self.message('user', '[colony] prepare carry-over')
        self.message('assistant', 'maintenance answer')
        self.usage(123, 999999)
        snap = context.transcript(self.s)
        self.assertEqual(context.tail(snap), [dict(role='user', text='  Original\n\nΩ  text. '),
                                              dict(role='assistant', text='  Answer\nverbatim ')])
        self.assertEqual(snap['tokens'], 123)
        self.assertEqual(context.transcript(self.s)['exchanges'], snap['exchanges'])

    def test_unfinished_exchange_postpones_and_a_large_one_keeps_its_start_and_end(self):
        self.message('user', 'START of the request. ' + 'x' * 6000); self.message('assistant', 'y' * 3000 + ' Done, at the end.')
        recent = context.tail(context.transcript(self.s))
        self.assertEqual([m['role'] for m in recent], ['user', 'trimmed', 'assistant'])
        self.assertTrue(recent[0]['text'].startswith('START of the request. '))
        self.assertTrue(recent[2]['text'].endswith(' Done, at the end.'))
        self.assertIn('[colony trimmed this exchange', recent[1]['text'])
        self.assertEqual(recent[1]['left'], 9040 - len(recent[0]['text']) - len(recent[2]['text']), 'what it says it left out')
        self.assertLessEqual(sum(len(m['text'].encode()) + 64 for m in recent), context.TAIL_BUDGET)
        self.message('user', 'pending')
        with self.assertRaisesRegex(ValueError, 'not completed'):
            context.tail(context.transcript(self.s))

    def test_codex_commentary_and_tools_cannot_start_refresh_even_if_screen_looks_idle(self):
        self.task('task_started')
        self.message('user', 'Explain whether this project can delegate its survey.')
        self.message('assistant', 'I will inspect the survey setup.', phase='commentary')
        self.event('response_item', dict(type='function_call', name='exec_command', arguments='{}'))
        self.message('assistant', 'The survey has several outstanding items.', phase='commentary')
        self.usage()
        self.assert_refresh_waits()
        self.message('assistant', 'Yes, it can delegate those items, for these reasons.')
        self.assert_refresh_waits()  # An emitted final message can precede the native turn's completion.
        self.task('task_complete', 'stale-turn')
        self.assert_refresh_waits()
        self.task('task_complete')
        with patch.object(context, 'safe', return_value=True), patch.object(console, 'type_into', return_value=True) as typed:
            context.tick(self.root)
        self.assertIn('Context carry-over', typed.call_args.args[1])

    def test_maintenance_answer_cannot_end_an_active_native_turn_before_task_complete(self):
        self.message('user', 'Earlier request.'); self.message('assistant', 'Earlier answer.')
        self.task('task_started')
        self.message('user', 'Can the survey delegate this work?')
        self.message('assistant', 'I am checking.', phase='commentary')
        self.message('user', '[colony] Context carry-over (fedcba0987654321).')
        self.message('assistant', '<colony-carry id="fedcba0987654321">Answer the latest question directly.</colony-carry>')
        self.usage()
        self.assert_refresh_waits()
        with self.assertRaisesRegex(ValueError, 'not completed'):
            context.tail(context.transcript(self.s))
        context.before_compact(self.root, 'codex', self.payload)
        job = context.read(context.file(self.root))['job']
        self.assertTrue(job['automatic'], 'native emergency compaction remains allowed')
        self.assertEqual(job['phase'], 'prepared')

    def test_answer_resumed_under_maintenance_mail_does_not_leave_a_permanent_refresh_hold(self):
        self.task('task_started'); self.message('user', 'Answer the survey question.')
        self.message('assistant', 'I am checking.', phase='commentary'); self.task('task_complete')
        self.task('task_started', 'resumed-turn')
        self.message('user', '[colony] Mail: finish the original answer.')
        self.message('assistant', 'Here is the original answer, with its evidence.')
        self.task('task_complete', 'resumed-turn'); self.usage()
        with patch.object(context, 'safe', return_value=True), patch.object(console, 'type_into', return_value=True) as typed:
            context.tick(self.root)
        self.assertIn('Context carry-over', typed.call_args.args[1])

    def test_codex_completion_survives_incremental_cache_reload_and_old_cache_is_rebuilt(self):
        self.task('task_started'); self.message('user', 'Give a complete answer.')
        self.message('assistant', 'Still investigating.', phase='commentary'); self.usage()
        snapshot = context.transcript(self.s)
        cache_file = next((board.home() / 'context-cache').glob('*.json'))
        # The old cursor already consumed the phase and turn events, but its prose alone cannot prove completion.
        legacy = {k: snapshot[k] for k in ('inode', 'offset', 'exchanges', 'current', 'tokens', 'window', 'usage_at',
                                         'markers', 'summary', 'compact', 'carries', 'preserved')}
        legacy['markers'] = list(legacy['markers'])
        atomic_json(cache_file, legacy); context._cache.clear()
        self.assert_refresh_waits()
        self.message('assistant', 'Here is the complete answer.')
        context._cache.clear()
        self.assert_refresh_waits()
        self.task('task_complete'); context._cache.clear()
        self.assertEqual(context.tail(context.transcript(self.s))[-1]['text'], 'Here is the complete answer.')

    def test_a_message_followed_by_another_before_any_reply_is_no_reason_to_wait(self):
        u, a = (lambda t: dict(role='user', text=t)), (lambda t: dict(role='assistant', text=t))
        snap = dict(exchanges=[[u('First ask.'), a('Done.')], [u('Could you look into this?')],
                               [u('Use the other program for that.'), a('Looked into it there.')]])
        self.assertEqual([m['text'] for m in context.tail(snap)],
                         ['First ask.', 'Done.', 'Could you look into this?', 'Use the other program for that.', 'Looked into it there.'])
        self.assertEqual(len(context.tail(snap, skip_pending=True)), 5, 'kept as said under native compaction too')
        snap['exchanges'].append([u('And one more thing.')])
        with self.assertRaisesRegex(ValueError, 'personal exchange has not completed'):
            context.tail(snap)                   # what they said last still waits for its answer
        self.assertEqual(len(context.tail(snap, skip_pending=True)), 5)

    def test_native_manual_compaction_turn_keeps_the_completed_scheduled_tail(self):
        words = 'Keep  exact\n\nΩ spacing. ' + ' x' * 2250
        self.task('task_started')
        self.message('user', words)
        self.message('assistant', 'Finished; do not repeat.')
        self.task('task_complete')
        self.state(phase='compacting')
        # Native thread/compact/start owns a new turn before it runs PreCompact.
        self.task('task_started', 'native-compaction-turn')
        snap = context.transcript(self.s)
        self.assertIsNone(snap['current'], 'the compaction turn contains no new personal input')
        self.assertFalse(snap['turn_input'])
        with self.assertRaisesRegex(ValueError, 'provider turn has not completed'):
            context.tail(snap)  # Scheduled dispatch must still wait while any native turn runs.
        cache_file = next((board.home() / 'context-cache').glob('*.json'))
        old = context.read(cache_file)
        old.update(version=context.TRANSCRIPT_VERSION - 1)
        old.pop('turn_input')
        atomic_json(cache_file, old)
        context._cache.clear()  # A new hook process must rebuild a cursor without input evidence.
        context.before_compact(self.root, 'codex', self.payload)
        job = context.read(context.file(self.root))['job']
        self.assertEqual(job['phase'], 'prepared')
        self.assertFalse(job.get('automatic'))
        self.assertFalse(job['mid_turn'])
        self.assertNotIn('tail_deferred', job)
        self.assertEqual(job['tail'], [dict(role='user', text=words),
                                       dict(role='assistant', text='Finished; do not repeat.')])
        self.assertEqual(context.transcript(self.s)['turn'], 'native-compaction-turn',
                         'preparation must not clear the real cached turn or let tick dispatch')

    def test_scheduled_precompact_keeps_unfinished_personal_exchange_guards(self):
        for state in ('commentary', 'final', 'maintenance', 'maintenance-final', 'unanswered'):
            with self.subTest(state=state):
                self.task('task_started', state)
                self.message('user', 'Answer this before refreshing: ' + state)
                if state != 'unanswered':
                    self.message('assistant', 'Still investigating.',
                                 phase='final_answer' if state == 'final' else 'commentary')
                if state.startswith('maintenance'):
                    self.message('user', '[colony] Maintenance clears only the prose cursor.')
                if state == 'maintenance-final':
                    self.message('assistant', 'Maintenance finished; the personal reply is still pending.')
                    snap = context.transcript(self.s)
                    self.assertIsNone(snap['current'])
                    self.assertFalse(snap['pending'])
                    self.assertTrue(snap['turn_input'], 'maintenance does not make this an empty native turn')
                if state == 'unanswered':
                    # Even an empty compaction turn cannot make a user-only exchange complete.
                    self.task('task_complete', state)
                    self.task('task_started', 'native-compaction-turn')
                self.state(phase='compacting')
                context.before_compact(self.root, 'codex', self.payload)
                job = context.read(context.file(self.root))['job']
                self.assertEqual(job['mid_turn'], state != 'unanswered')
                self.assertEqual(job['tail'], [])
                self.assertIn('not completed', job['tail_deferred'])

    def test_ready_refresh_rechecks_new_personal_input_before_compact_dispatch(self):
        self.message('user', 'First request.'); self.message('assistant', 'First answer.')
        self.state(carry_turn='earlier-carry-turn')
        calls = 0
        def looks_idle(root, why=None):
            nonlocal calls
            calls += 1
            if calls == 2:
                self.task('task_started', 'new-turn')
                self.message('user', 'Wait, first answer this follow-up.')
                self.message('assistant', 'I will check that too.', phase='commentary')
            return True
        with patch.object(context, 'safe', side_effect=looks_idle), patch.object(console, 'type_into') as typed:
            context.tick(self.root)
        typed.assert_not_called()
        self.assertFalse(context.refreshing(self.root))

    def test_carry_stop_waits_for_its_native_completion_without_requesting_another_carry(self):
        self.carry_stop_waits(turn_id='carry-turn')

    def test_carry_stop_without_turn_id_waits_for_the_active_native_turn(self):
        self.carry_stop_waits()

    def carry_stop_waits(self, **stop):
        from colony import continuation
        self.message('user', 'Answer this first.'); self.message('assistant', 'Here is the answer.'); self.usage()
        with patch.object(context, 'safe', return_value=True), patch.object(console, 'type_into', return_value=True) as typed:
            context.tick(self.root)
            job = context.read(context.file(self.root))['job']
            self.task('task_started', 'carry-turn')
            self.message('user', f'[colony] Context carry-over ({job["id"]}).')
            carry = f'<colony-carry id="{job["id"]}">Nothing needs repeating.</colony-carry>'
            self.message('assistant', carry)
            self.assertTrue(context.carry_reply(self.root, 'codex', dict(self.payload, hook_event_name='Stop',
                            last_assistant_message=carry, **stop)))
            with patch.object(continuation, 'hold') as held:
                context.tick(self.root); context.tick(self.root)
            held.assert_not_called()
            self.assertEqual(context.read(context.file(self.root))['job']['phase'], 'ready')
            self.assertEqual(len(typed.call_args_list), 1, 'no second carry while its native turn finishes')
            self.task('task_complete', 'carry-turn')
            context.tick(self.root)
        self.assertEqual([call.args[1] for call in typed.call_args_list][1:], ['/compact'])

    def test_claude_tool_use_prose_waits_for_an_end_turn_reply(self):
        self.s['provider'] = 'claude'
        atomic_json(context.file(self.root, 'context-session.json'), self.s)
        board.save_registry({'projects': [], 'settings': {'provider': 'claude', 'messaging': False}})
        def append(event):
            with self.path.open('a') as stream:
                stream.write(json.dumps(event) + '\n')
        append(dict(type='user', message=dict(content='Answer the survey question.')))
        append(dict(type='assistant', message=dict(content=[dict(type='text', text='I will inspect the files.'),
                    dict(type='tool_use', id='tool-1', name='Read', input={})], stop_reason='tool_use',
                    usage=dict(input_tokens=125000))))
        context.usage(self.root, dict(session_id='exact-id', context_window=dict(context_window_size=200000,
                      current_usage=dict(input_tokens=125000))))
        self.assert_refresh_waits()
        append(dict(type='assistant', message=dict(content=[dict(type='text', text='Here is the answer.')],
                    stop_reason='end_turn')))
        with patch.object(context, 'safe', return_value=True), patch.object(console, 'type_into', return_value=True) as typed:
            context.tick(self.root)
        self.assertIn('Context carry-over', typed.call_args.args[1])

    def claude(self, tokens, stop='end_turn', window=1_000_000):
        """A Claude conversation at `tokens`, its last reply ended (or still using a tool)."""
        if self.s['provider'] != 'claude':
            self.s['provider'] = 'claude'
            atomic_json(context.file(self.root, 'context-session.json'), self.s)
            board.save_registry({'projects': [], 'settings': {'provider': 'claude', 'messaging': False}})
        with self.path.open('a') as stream:
            stream.write(json.dumps(dict(type='user', message=dict(content='What did we settle?'))) + '\n')
            stream.write(json.dumps(dict(type='assistant', message=dict(content=[dict(type='text', text='This.')],
                         stop_reason=stop, usage=dict(input_tokens=tokens)))) + '\n')
        context.usage(self.root, dict(session_id='exact-id', context_window=dict(context_window_size=window,
                      current_usage=dict(input_tokens=tokens))))

    def test_a_quiet_conversation_is_refreshed_while_its_cache_still_holds_it(self):
        def quiet(minutes, tokens):
            """A Claude conversation at `tokens`, its last call `minutes` ago; whether a tick asks for a carry-over."""
            self.claude(tokens)
            stamp = time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(time.time() - minutes * 60))
            with self.path.open('a') as stream:
                stream.write(json.dumps(dict(type='assistant', timestamp=stamp, message=dict(
                    content=[dict(type='text', text='Done.')], stop_reason='end_turn', usage=dict(input_tokens=tokens)))) + '\n')
            atomic_json(context.file(self.root), {})
            with patch.object(context, 'safe', return_value=True), patch.object(console, 'type_into', return_value=True) as typed:
                context.tick(self.root)
            if not typed.called:
                return False
            self.assert_topic_request(typed.call_args.args[1], context.read(context.file(self.root))['job'])
            return True
        self.assertTrue(quiet(52, 130_000))          # 52 minutes of a one-hour cache: refreshed while it holds
        self.assertEqual(context.read(context.file(self.root))['job']['reason'], 'quiet before its cache runs out')
        self.assertFalse(quiet(40, 130_000))         # too soon: the conversation may well go on
        self.assertFalse(quiet(58, 130_000))         # too late for the carry-over and the compaction to read it cached
        self.assertFalse(quiet(52, 110_000))         # too small to be worth losing any detail for
        # a program whose cache life colony doesn't know is never refreshed for quiet; the size threshold still is
        board.save_registry({'projects': [], 'settings': {'provider': 'codex', 'messaging': False}})
        self.assertIsNone(context.due(self.root, {}, 130_000, 1_000_000, time.time(), 52 * 60))
        self.assertEqual(context.due(self.root, {}, 700_000, 1_000_000, time.time(), 52 * 60), 'context threshold')

    def quiet_anchor(self):
        self.claude(130_000)
        stamp = '2026-11-01T00:00:00Z'
        with self.path.open('a') as stream:
            stream.write(json.dumps(dict(type='assistant', timestamp=stamp, message=dict(
                content='Done.', stop_reason='end_turn', usage=dict(input_tokens=130_000)))) + '\n')
        return stamp, board.epoch(stamp)

    def quiet_decisions(self):
        return [row for row in board.read(self.root, 'context-history.jsonl') if row['status'] == 'quiet_refresh_window']

    def test_quiet_window_records_its_existing_job_once_when_it_closes(self):
        stamp, at = self.quiet_anchor()
        st = self.state('ready', closed=True, reason='topic closed', waiting='A note waits to be delivered first.')
        with patch.object(context, 'safe', return_value=False):
            for minutes in (50, 52, 56):
                with patch.object(context.time, 'time', return_value=at + minutes * 60):
                    context.tick(self.root)
            self.assertEqual(self.quiet_decisions(), [])
            for minutes in (57, 58, 59):
                with patch.object(context.time, 'time', return_value=at + minutes * 60):
                    context.tick(self.root)
        [row] = self.quiet_decisions()
        self.assertEqual(row['project'], self.root.name)
        self.assertEqual((row['session'], row['program'], row['last_call_at']), (self.s['id'], 'claude', stamp))
        self.assertEqual((row['tokens'], row['context_window']), (130_000, 1_000_000))
        self.assertEqual(row['last_checked_at'], '2026-11-01T00:56:00Z')
        self.assertEqual((row['outcome'], row['reason']), ('skipped', 'existing_job'))
        self.assertEqual((row['job_id'], row['phase'], row['job_cause']), (st['job']['id'], 'ready', 'topic_closed'))

    def test_quiet_window_logs_dispatch_without_a_duplicate_at_close(self):
        stamp, at = self.quiet_anchor()
        with patch.object(context, 'safe', return_value=True), patch.object(console, 'type_into', return_value=True) as typed:
            with patch.object(context.time, 'time', return_value=at + 52 * 60):
                context.tick(self.root)
                context.tick(self.root)
            [row] = self.quiet_decisions()
            typed.assert_called_once()
            self.assertEqual((row['outcome'], row['reason'], row['last_call_at']), ('dispatched', 'quiet_refresh', stamp))
            self.assertEqual(row['job_id'], context.read(context.file(self.root))['job']['id'])
            with patch.object(context.time, 'time', return_value=at + 57 * 60):
                context.tick(self.root)
        self.assertEqual(self.quiet_decisions(), [row])

    def test_quiet_window_records_cooldown_when_no_job_was_created(self):
        _, at = self.quiet_anchor()
        atomic_json(context.file(self.root), dict(retry_after=at + 3600))
        with patch.object(context.time, 'time') as clock:
            for minutes in (49, 51, 56, 58):
                clock.return_value = at + minutes * 60
                context.tick(self.root)
        [row] = self.quiet_decisions()
        self.assertEqual((row['outcome'], row['reason']), ('skipped', 'cooldown'))
        self.assertEqual(row['last_checked_at'], '2026-11-01T00:56:00Z')
        self.assertFalse(context.read(context.file(self.root)).get('job'))

    def test_quiet_window_records_console_flags_or_unanswered_input_without_its_text(self):
        _, at = self.quiet_anchor()
        with patch.object(console, 'running', return_value=True), patch.object(console, 'attached', return_value=True), \
                patch.object(console, 'drafting', return_value=False), \
                patch.object(console, 'snapshot', return_value=dict(state='idle', resting=True)), \
                patch('colony.continuation.hold', return_value=True), patch.object(context.time, 'time') as clock:
            for minutes in (52, 58):
                clock.return_value = at + minutes * 60
                context.tick(self.root)
        [row] = self.quiet_decisions()
        self.assertEqual((row['reason'], row['state'], row['attached'], row['draft'], row['resting']),
                         ('console_attached', 'idle', True, False, True))

        with self.path.open('a') as stream:
            stream.write(json.dumps(dict(type='assistant', timestamp='2026-11-01T01:00:00Z', message=dict(
                content='Done.', stop_reason='end_turn', usage=dict(input_tokens=130_000)))) + '\n')
            stream.write(json.dumps(dict(type='user', timestamp='2026-11-01T01:00:01Z', message=dict(
                content='Private text that must stay in the transcript.'))) + '\n')
        with patch.object(context.time, 'time') as clock:
            for minutes in (112, 118):
                clock.return_value = at + minutes * 60
                context.tick(self.root)
        _, row = self.quiet_decisions()
        self.assertEqual((row['reason'], row['input_kind'], row['input_line']), ('unanswered_exchange', 'personal', 5))
        self.assertEqual(row['last_turn_end_at'], '2026-11-01T01:00:00Z')
        self.assertNotIn('Private text', json.dumps(row))

    def test_quiet_window_records_a_transcript_read_error_once(self):
        _, at = self.quiet_anchor()
        with patch.object(board, 'projects', return_value=[self.root]), patch.object(context.time, 'time') as clock:
            clock.return_value = at + 49 * 60
            context.tick_all()
            self.path.unlink()
            for minutes in (51, 56, 58, 59):
                clock.return_value = at + minutes * 60
                context.tick_all()
        [row] = self.quiet_decisions()
        self.assertEqual((row['reason'], row['error'], row['error_stage']), ('read_error', 'FileNotFoundError', 'transcript'))
        self.assertEqual(row['last_checked_at'], '2026-11-01T00:56:00Z')

    def test_quiet_mail_at_the_idle_mark_has_its_turn_before_the_quiet_refresh(self):
        # Dec 7: the quiet refresh asked a project for its carry-over with the quiet message that freed its work
        # waiting, the request handed it over, and no turn followed for five hours. The person's idea: an agent idle
        # with quiet mail is at a fine moment to read it, so at that mark it gets a turn (monitor.py) and the refresh
        # waits for the next quiet stretch
        from colony import mail
        def mark(minutes):
            stamp = time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(time.time() - minutes * 60))
            with self.path.open('a') as stream:
                stream.write(json.dumps(dict(type='assistant', timestamp=stamp, message=dict(
                    content=[dict(type='text', text='Done.')], stop_reason='end_turn', usage=dict(input_tokens=130_000)))) + '\n')
            return context.quiet_mark(self.root)
        self.claude(130_000)
        self.assertEqual([mark(m) for m in (40, 52, 58)], [False, True, False], "the quiet refresh's own stretch")
        self.assertTrue(context.quiet_cold(self.root), "past it, a small model reads what reaches it (monitor.py)")
        mark(52)
        self.assertFalse(context.quiet_cold(self.root), "at its mark it is not past it")
        due = lambda: context.due(self.root, {}, 130_000, 1_000_000, time.time(), 52 * 60)
        quiet = [{'id': 'm1', 'delivered_at': None, 'quiet': True}]
        with patch.object(mail, 'read_inbox', return_value=quiet), patch.object(mail, 'blocker', return_value=None):
            self.assertIsNone(due(), 'quiet mail waiting: its turn first')
        paused = {'code': 'project-paused', 'reason': 'the person paused it'}
        with patch.object(mail, 'read_inbox', return_value=quiet), patch.object(mail, 'blocker', return_value=paused):
            self.assertEqual(due(), 'quiet before its cache runs out', 'mail that cannot be handed over holds nothing')
        self.assertEqual(due(), 'quiet before its cache runs out', 'nothing waiting: refreshed as before')
        board.add_note(self.root, None, 'A quiet status receipt', author='colony', quiet=True)
        self.assertEqual(len(context.quiet_waiting(self.root)[1]), 1, 'a quiet note has its turn too')
        board.add_note(self.root, None, 'For your next turn', author='person', low=True)
        self.assertEqual(len(context.quiet_waiting(self.root)[1]), 1, "not one the person left for the next turn")
        board.save_registry({'projects': [], 'settings': {'provider': 'codex', 'messaging': False}})
        self.assertFalse(context.quiet_mark(self.root), "not the program its conversation is on: no mark")
        from colony import hibernate
        with patch.object(hibernate, 'asleep', return_value={'at': '2026-12-06T00:00:00Z'}):
            self.assertTrue(context.quiet_cold(self.root), "asleep is past its mark, whatever its program")

    def test_a_closed_topic_waits_for_the_turn_that_closed_it_then_compacts_with_its_line_carried(self):
        self.claude(400_000, stop='tool_use')
        told = context.close_topic(self.root, 'The send box is type and Enter; the person chose it.')
        self.assertIn('next pause', told)
        self.assertIn('Before ending this reply, run colony topic-closed --open', told)
        self.assertIn('--open "nothing open"', told)
        self.assert_refresh_waits(holds=False)       # mid-turn: nothing typed, and the closing is not dropped
        job = context.read(context.file(self.root))['job']
        self.assertEqual((job['phase'], job['closed']), ('ready', True))
        told = context.close_topic(self.root, 'R150, whether helpers compact too', parked=True,
                                   open_text='Export works locally. Publish it?')
        self.assertNotIn('Before ending this reply', told)
        context.close_topic(self.root, open_text='Export is deployed. Keep its old URL?')
        self.claude(401_000)
        with patch.object(context, 'safe', return_value=True), patch.object(console, 'type_into', return_value=True) as typed:
            context.tick(self.root)
        self.assertEqual(typed.call_args.args[1], '/compact ' + context.FOCUS)
        carry = context.read(context.file(self.root))['job']['carry']
        self.assertEqual(carry, f"{context.OPEN_HEADING}\nExport is deployed. Keep its old URL?\n\n"
                                f"{context.CLOSED_HEADING}\n- Settled: The send box is type and Enter; the person chose it."
                                "\n- Parked: R150, whether helpers compact too")
        self.assertEqual(context.file(self.root, 'context-carried.md').read_text(),
                         carry + '\n\nTheir discussion: colony history rollout.0\n')

    def running_turn(self, tokens):
        """A Codex turn still at work, its conversation at `tokens` of a 200k window."""
        self.task('task_started', 'long-turn')
        self.message('user', 'Build the next item.')
        self.message('assistant', 'Editing the export.', phase='commentary')
        self.usage(tokens)

    def test_a_closed_topic_past_the_refresh_size_holds_continuation_and_asks_for_missing_open_topics(self):
        """R230: a topic closed at a turn's end, and Codex's goal began the next turn a second later; the closed
        topic's refresh held nothing, and kept the size's refresh, which would have, from being recorded."""
        self.running_turn(100_000)                       # under the refresh size (120k of 200k)
        self.assertIn('next pause', context.close_topic(self.root, 'The export settled.'))
        self.assertFalse(context.refreshing(self.root), 'under the size, a closed topic still holds nothing')
        self.usage(130_000)
        self.assertTrue(context.refreshing(self.root), 'past it, the closed topic holds in place of the size refresh')
        self.assert_refresh_waits(holds=True)
        self.task('task_complete', 'long-turn')
        from colony import continuation
        with patch.object(context, 'safe', return_value=True), patch.object(continuation, 'hold', return_value=True), \
                patch.object(console, 'type_into', return_value=True) as typed:
            context.tick(self.root)
            job = context.read(context.file(self.root))['job']
            self.assertEqual(job['phase'], 'requested')
            prompt = typed.call_args.args[1]
            self.assertIn(f'[colony] Context carry-over ({job["id"]})', prompt)
            self.assertIn('each still-open topic, where it stands and its open question', prompt)
            self.assertNotIn('topic that ended', prompt)
            self.assertIn(f'<colony-carry id="{job["id"]}">...</colony-carry>', prompt)
            self.assertTrue(context.holds_delivery(self.root, prompt))
            self.task('task_started', 'carry-turn')
            answer = f'<colony-carry id="{job["id"]}">nothing open</colony-carry>'
            self.assertTrue(context.carry_reply(self.root, 'codex', dict(self.payload, hook_event_name='Stop',
                            turn_id='carry-turn', last_assistant_message=answer)))
            self.usage(100_000)
            self.assertTrue(context.refreshing(self.root), 'a dispatched refresh holds through its answer at any size')
            context.tick(self.root)
            typed.assert_called_once()
            self.task('task_complete', 'carry-turn')
            context.tick(self.root)
            self.assertEqual(typed.call_args.args[1], '/compact')
        carry = context.read(context.file(self.root))['job']['carry']
        self.assertEqual(carry, f'{context.OPEN_HEADING}\nnothing open\n\n'
                                f'{context.CLOSED_HEADING}\n- Settled: The export settled.')

    def test_a_closed_topic_above_the_refresh_size_stops_holding_if_its_turn_never_ends(self):
        self.running_turn(130_000)
        context.close_topic(self.root, 'The export settled.')
        now = time.time()
        with patch('time.time', return_value=now):
            self.assert_refresh_waits(holds=True)
        with patch('time.time', return_value=now + context.TURN_WAIT + 1):
            self.assert_refresh_waits(holds=False)
            self.assert_refresh_waits(holds=False)
            st = context.read(context.file(self.root))
            self.assertEqual(st['job']['phase'], 'deferred')
            self.assertGreater(st['retry_after'], time.time())
            self.assertIn('The export settled.', context.carries(st)[self.s['id']]['text'])

    def test_a_refresh_due_mid_turn_stays_recorded_until_the_turn_ends(self):
        """R230: deferred while the turn ran, and recorded only after it, the refresh's hold came after Codex's goal
        had begun the next turn; now it is in place as the turn ends, and then sent."""
        from colony import continuation
        self.running_turn(130_000)
        for _ in range(3):
            self.assert_refresh_waits(holds=True)
        job = context.read(context.file(self.root))['job']
        self.assertEqual((job['phase'], job['reason']), ('due', 'context threshold'))
        self.usage(140_000)
        self.assert_refresh_waits(holds=True)
        self.assertEqual(context.read(context.file(self.root))['job']['before'], 140_000, 'the size it will refresh')
        self.assertNotIn('deferred', [r['status'] for r in board.read(self.root, 'context-history.jsonl')])
        self.task('task_complete', 'long-turn')
        with patch.object(context, 'safe', return_value=True), patch.object(continuation, 'hold', return_value=True), \
                patch.object(console, 'type_into', return_value=True) as typed:
            context.tick(self.root)
        self.assert_topic_request(typed.call_args.args[1], job)

    def test_a_turn_that_never_seems_to_end_stops_holding_continuation(self):
        """A transcript that missed its turn's end must not hold the project's continuation for ever."""
        self.running_turn(130_000)
        self.assert_refresh_waits(holds=True)
        st = context.read(context.file(self.root)); st['job']['at'] = time.time() - context.TURN_WAIT - 1
        atomic_json(context.file(self.root), st)
        self.assert_refresh_waits(holds=False)
        st = context.read(context.file(self.root))
        self.assertEqual(st['job']['phase'], 'deferred')
        self.assertGreater(st['retry_after'], time.time() + context.COOLDOWN - 60, 'not recorded again at the next tick')
        self.assert_refresh_waits(holds=False)
        row = board.read(self.root, 'context-history.jsonl')[-1]
        self.assertEqual(row['status'], 'deferred')
        self.assertIn('It stayed so for 60 minutes', row['reason'])

    def test_a_waiting_refresh_says_why_once_for_each_stretch(self):
        """R230: refreshes waited ten minutes to nine hours past their size with nothing in the history to say why."""
        from colony import continuation
        self.running_turn(100_000)
        context.close_topic(self.root, 'The export settled.')
        for _ in range(3):
            with patch.object(context, 'safe', return_value=True), patch.object(console, 'type_into') as typed:
                context.tick(self.root)
        typed.assert_not_called()
        waits = lambda: [r['reason'] for r in board.read(self.root, 'context-history.jsonl') if r['status'] == 'waiting']
        self.assertEqual(waits(), ['The latest provider turn has not completed.'], "the closed topic's wait, once")
        self.task('task_complete', 'long-turn')
        reasons = iter(['Its console is open on a screen.'] * 3 + ['Mail waits to be delivered first.'] * 2)
        with patch.object(context, 'unsafe', side_effect=lambda root: next(reasons)), \
                patch.object(continuation, 'hold', return_value=True), patch.object(console, 'type_into') as typed:
            for _ in range(5):
                context.tick(self.root)
        typed.assert_not_called()
        self.assertEqual(waits(), ['The latest provider turn has not completed.', 'Its console is open on a screen.',
                                   'Mail waits to be delivered first.'], 'one line as each wait begins')
        self.assertEqual(context.read(context.file(self.root))['job']['phase'], 'ready', 'still waiting, not dropped')

    def test_each_reason_a_refresh_may_not_be_sent_is_named(self):
        from colony import usage, mail
        with patch.object(console, 'running', return_value=True), patch.object(console, 'attached', return_value=False), \
                patch.object(console, 'drafting', return_value=False), \
                patch.object(console, 'snapshot', return_value={'state': 'idle'}) as screen, \
                patch.object(usage, 'paused', return_value={}) as paused, \
                patch.object(board, 'open_notes', return_value=[]) as notes, patch.object(mail, 'read_inbox', return_value=[]) as inbox:
            why = []
            self.assertTrue(context.safe(self.root, why)); self.assertEqual(why, [])
            for expected, change in (
                    ("Its console's screen reads working, not idle.", lambda: setattr(screen, 'return_value', {'state': 'working'})),
                    ('A usage pause holds it.', lambda: setattr(paused, 'return_value', {str(self.root): {}})),
                    ('A note waits to be delivered first.', lambda: setattr(notes, 'return_value', [dict(delivered_at=None)])),
                    ('Mail waits to be delivered first.', lambda: setattr(inbox, 'return_value', [dict(id='m1', delivered_at=None)]))):
                with self.subTest(expected=expected):
                    screen.return_value, paused.return_value, notes.return_value, inbox.return_value = {'state': 'idle'}, {}, [], []
                    change()
                    why = []
                    self.assertFalse(context.safe(self.root, why))
                    self.assertEqual(why, [expected])
            screen.return_value, paused.return_value, notes.return_value, inbox.return_value = {'state': 'idle'}, {}, [], []
            for name, expected in (('attached', 'Its console is open on a screen.'), ('drafting', 'Text is being written in its box.')):
                with patch.object(console, name, return_value=True):
                    self.assertEqual(context.unsafe(self.root), expected)
            with patch.object(console, 'running', return_value=False):
                self.assertEqual(context.unsafe(self.root), 'Its console is not running.')

    def test_open_topics_and_closing_lines_have_independent_byte_limits(self):
        self.message('user', 'The request. ' + 'x' * 6000)
        self.message('assistant', 'y' * 6000 + ' The answer.')
        self.usage()
        closed = 'é' * 1234
        context.close_topic(self.root, closed)
        before = context.read(context.file(self.root))
        with self.assertRaisesRegex(ValueError, r'closing line to 9 bytes or fewer \(it is 10\)'):
            context.close_topic(self.root, 'é' * 5, open_text='Cannot save a partial update.')
        self.assertEqual(context.read(context.file(self.root)), before)
        opened = 'Ω' * 1250
        with self.assertRaisesRegex(ValueError, r'open topics to 2,500 bytes or fewer \(they are 2,502\)'):
            context.close_topic(self.root, '123456789', open_text=opened + 'Ω')
        self.assertEqual(context.read(context.file(self.root)), before)
        context.close_topic(self.root, '123456789')
        context.close_topic(self.root, open_text=opened)
        context.before_compact(self.root, 'codex', self.payload)
        self.event('compacted', dict(message='A native summary.'))
        prompt = dict(self.payload, hook_event_name='UserPromptSubmit')
        restored = context.on_prompt(self.root, 'codex', prompt)
        self.assertIn(opened, restored)
        self.assertIn(f'- Settled: {closed}\n- Settled: 123456789', restored)
        self.assertIn('The request.', restored)
        self.assertIn('The answer.', restored)
        self.assertLessEqual(len(restored.encode()), context.OUTPUT_BUDGET)

    def test_open_only_works_through_the_cli_and_is_fresh_until_the_next_compaction(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from colony import cli
        out = StringIO()
        self.usage(50_000)
        with patch.object(board, 'root_of', return_value=self.root), redirect_stdout(out):
            self.assertEqual(cli.main(['topic-closed', '--open', 'nothing open']), 0)
            self.assertIn('Open topics recorded.', out.getvalue())
            self.assertNotIn('job', context.read(context.file(self.root)))
            self.usage(100_000)
            self.assertEqual(cli.main(['topic-closed', '--parked', 'In the notes. Which view?']), 0)
        self.assertNotIn('Before ending this reply', out.getvalue())
        self.assertTrue(context.read(context.file(self.root))['job']['has_open'])
        context.before_compact(self.root, 'codex', self.payload)
        self.event('compacted', dict(message='Native summary.'))
        prompt = dict(self.payload, hook_event_name='UserPromptSubmit')
        restored = context.on_prompt(self.root, 'codex', prompt)
        context.delivered(self.root, prompt)
        self.message('developer', restored)
        context.on_prompt(self.root, 'codex', prompt)
        self.usage(100_000)
        told = context.close_topic(self.root, 'The view is a list.')
        self.assertIn('Before ending this reply', told)
        carry = context.read(context.file(self.root))['job']['carry']
        self.assertEqual(carry, f'{context.CLOSED_HEADING}\n- Settled: The view is a list.')

    def test_the_carry_points_to_its_discussion_even_when_the_history_ledger_is_behind(self):
        from colony import history, providers
        source = ('codex', providers.get('codex'), self.path)
        with patch.object(history, '_sources', return_value=[source]):
            self.message('user', 'This belongs in the first span.')
            history.scan(self.root)
            self.event('compacted', dict(message='First summary.'))
            self.message('user', 'Could the new export keep its old URL?')
            self.message('assistant', 'The content is ready. The URL still needs a decision.')
            self.usage()
            context.close_topic(self.root, 'The export content is ready.', open_text='Which URL should it use?')
            context.before_compact(self.root, 'codex', self.payload)
            self.event('compacted', dict(message='Second summary.'))
            prompt = dict(self.payload, hook_event_name='UserPromptSubmit')
            restored = context.on_prompt(self.root, 'codex', prompt)
            self.assertEqual(restored.count('Their discussion: colony history '), 1)
            self.assertIn('Their discussion: colony history rollout.1', restored)
            self.assertTrue(any(line.startswith('rollout.1 ') for line in history.ledger_lines(self.root)))
            self.assertIn('Could the new export keep its old URL?', history.show(self.root, 'rollout.1', raw=True))

    def lead_market(self):
        from colony import bench, providers, selection
        picks = {'codex': dict(model='source', effort='high', target=59.5),
                 'claude': dict(model='destination', effort='high', evidence={'score': 65})}
        rows = [dict(model=pick['model'], effort='high', value=score, version='5', date='2026-12-17',
                     benchmark='Intelligence Index', domain='overall', unit='points', kind='independent',
                     source=bench.API_SOURCE, url='test') for pick, score in zip(picks.values(), (61, 58))]
        self.enterContext(patch.object(bench, 'records', return_value=rows))
        self.enterContext(patch.object(providers, 'usable', return_value=True))
        self.enterContext(patch.object(providers, 'available', side_effect=lambda p: [
            (picks[providers.key(p)]['model'], 'Main')]))
        self.enterContext(patch.object(providers, 'efforts_of', return_value=['high', 'low']))
        self.enterContext(patch.object(selection, 'auto', side_effect=lambda family, role, root=None: picks[family]))
        return rows

    def test_a_hand_move_requires_the_selected_effort_on_the_current_index(self):
        from colony import pool
        rows = self.lead_market()
        with patch.object(pool, 'agent_room', return_value=None):
            for pick in ({'model': 'destination', 'effort': 'low'}, {'model': 'missing', 'effort': 'high'}):
                with self.assertRaisesRegex(ValueError, 'comparable|unavailable'):
                    context.move(self.root, 'claude', requested=pick, person=False)
            rows[1]['version'] = '4'
            with self.assertRaisesRegex(ValueError, 'comparable'):
                context.move(self.root, 'claude', person=False)
            self.assertNotIn('job', context.read(context.file(self.root)))

    def test_a_move_the_person_asked_for_goes_through_whatever_the_scores_say(self):
        from colony import pool
        rows = self.lead_market()
        rows[1]['value'] = 40
        with patch.object(pool, 'agent_room', return_value='its week is used up'), \
                self.assertRaisesRegex(ValueError, 'used up'):
            context.move(self.root, 'claude')
        with patch.object(pool, 'agent_room', return_value=None):
            with self.assertRaisesRegex(ValueError, 'unavailable'):
                context.move(self.root, 'claude', requested={'model': 'missing', 'effort': 'high'})
            job = context.move(self.root, 'claude')
            job.update(phase='moving', carry='Continue the invoice.')
            atomic_json(context.file(self.root), {'job': job})
            rows[1]['value'] = None      # no score at all by the time the carry is written
            with patch.object(console, 'forget_conversation'), patch.object(console, 'reload'), \
                    patch.object(board, 'deploy'), patch.object(context, 'first_word'):
                context._move(self.root, job, self.s)
        self.assertEqual(board.project_settings(self.root)[0]['provider'], 'claude')

    def test_a_move_rechecks_the_actual_scores_after_the_carry_before_changing_anything(self):
        from colony import lead_moves, pool, usage
        rows = self.lead_market()
        self.enterContext(patch.object(pool, 'agent_room', return_value=None))
        self.enterContext(patch.object(lead_moves, 'selected', return_value={'to': 'claude'}))
        self.enterContext(patch.object(lead_moves, 'bad_times', return_value=[]))
        self.enterContext(patch.object(usage, 'pressure_gap', return_value=(True, 'room')))
        self.enterContext(patch.object(usage, 'builds_stop', return_value=None))
        self.enterContext(patch.object(pool, '_shut', return_value=None))
        self.enterContext(patch.object(usage, 'destination_margin', return_value=70))
        paused = self.enterContext(patch.object(usage, 'paused', return_value={}))
        forgot = self.enterContext(patch.object(console, 'forget_conversation'))
        reload = self.enterContext(patch.object(console, 'reload'))
        for kind, value in (('hand', 57), ('hand', None), ('pace', 57), ('spent', 57)):
            with self.subTest(kind=kind, value=value):
                if kind == 'spent':
                    paused.return_value[str(self.root)] = dict(
                        provider='codex', window='weekly', moving='claude', resets_at=time.time() + 86400)
                rows[1]['value'] = 58
                job = context.move(self.root, 'claude', automatic=None if kind == 'hand' else 'room',
                                   automatic_kind=kind, person=False)
                job.update(phase='moving', carry='Continue the invoice.')
                atomic_json(context.file(self.root), {'job': job})
                rows[1]['value'] = value
                context._move(self.root, job, self.s)
                saved = context.read(context.file(self.root))['job']
                self.assertEqual((saved['phase'], saved['carry']), ('deferred', job['carry']))
                self.assertIn('57, below 57.5' if value else 'no comparable', saved['reason'])
                self.assertEqual(board.project_settings(self.root)[0]['provider'], 'codex')
                self.assertNotIn(str(self.root), usage.moves())
                forgot.assert_not_called()
                reload.assert_not_called()

    def test_a_lead_moved_off_a_short_week_goes_home_once_that_week_resets(self):
        from colony import lead_moves, pool, usage
        rows = self.lead_market()
        now = time.time()
        for p in (patch.object(pool, 'week', return_value=(3, now + 6 * 86400)),
                  patch.object(usage, 'builds_stop', return_value=None), patch.object(usage, 'paused', return_value={}),
                  patch.object(lead_moves, 'bad_times', return_value=[]), patch.object(console, 'forget_conversation'),
                  patch.object(console, 'reload'), patch.object(board, 'deploy'), patch.object(context, 'first_word')):
            self.enterContext(p)
        room = self.enterContext(patch.object(pool, 'agent_room', return_value=None))
        def left(why, until=now - 60):
            board.save_json(usage.folder() / 'moves.json', {str(self.root): {
                'from': 'claude', 'to': 'codex', 'at': now - 9000, 'why': why, 'until': until, 'left': {'claude': until}}})
            return lead_moves.homeward(self.root, now)
        rows[1]['value'] = 61
        for why in ('spent', 'pace'):
            self.assertEqual((left(why) or {}).get('to'), 'claude', why)
        self.assertIn('week has reset', left('spent')['reason'])
        for why in ('hand', 'return'):
            self.assertEqual(left(why), {}, 'the person\'s own move stands, and a return is not undone')
        self.assertEqual(left('spent', now + 6 * 86400), {}, 'the week it left is still the same one')
        room.return_value = 'full'
        self.assertEqual(left('spent'), {})
        room.return_value = None
        rows[1]['value'] = 60
        self.assertEqual(left('spent'), {}, 'a program scoring lower is no home to go back to')
        rows[1]['value'] = 61
        back = left('spent')
        job = context.move(self.root, 'claude', automatic=back['reason'], automatic_kind='return')
        job.update(phase='moving', carry='Continue the invoice.')
        atomic_json(context.file(self.root), {'job': job})
        context._move(self.root, job, self.s)
        self.assertEqual(board.project_settings(self.root)[0]['provider'], 'claude')
        landing = context.read(context.file(self.root))['job']['landing']
        self.assertEqual(landing['kind'], 'return')
        self.assertNotIn('by pace', landing['reason'])

    def test_a_destination_pin_waits_for_the_move_and_must_match_the_source_pin(self):
        from colony import pool
        rows = self.lead_market()
        self.enterContext(patch.object(pool, 'agent_room', return_value=None))
        board.project_settings(self.root, {'model': 'source', 'effort': 'high'})
        requested = {'model': 'destination', 'effort': 'high'}
        with self.assertRaisesRegex(ValueError, '58, below 61'):
            context.move(self.root, 'claude', requested=requested, person=False)
        rows[1]['value'] = 61
        job = context.move(self.root, 'claude', requested=requested, person=False)
        self.assertEqual(board.project_settings(self.root)[1]['model'], 'source')
        job.update(phase='moving', carry='Continue the invoice.')
        atomic_json(context.file(self.root), {'job': job})
        with patch.object(console, 'forget_conversation'), patch.object(console, 'reload'), \
                patch.object(board, 'deploy'), patch.object(context, 'first_word'):
            context._move(self.root, job, self.s)
        own = board.project_settings(self.root)[1]
        self.assertEqual((own['provider'], own['model'], own['effort']), ('claude', 'destination', 'high'))

    def test_project_settings_queues_one_handoff_and_keeps_existing_holds(self):
        from colony import lead, pool
        self.lead_market()
        self.message('user', 'Finish the catalog.')
        self.message('assistant', 'Editing done. Review is on hold.')
        self.usage(30000)
        body = dict(project=lead.identity(self.root), source='codex', to='claude')
        with patch.object(board, 'projects', return_value=[self.root]), patch.object(pool, 'agent_room', return_value=None):
            self.assertIn('Hand off to Claude Code', board.handoff_panel(self.root))
            self.assertIn('queued', board.request_handoff(board.registry(), body))
            job = context.read(context.file(self.root))['job']
            self.assertEqual((job['phase'], job['move_to']), ('due', 'claude'))
            self.assertNotIn('automatic', job)
            self.assertIn('Handoff to Claude Code in progress', board.handoff_panel(self.root))
            self.assertNotIn('<button', board.handoff_panel(self.root))
            with self.assertRaisesRegex(ValueError, 'already under way'):
                board.request_handoff(board.registry(), body)
            self.assertEqual(context.read(context.file(self.root))['job'], job)
            self.assertEqual(board.program_mode(self.root), 'auto')
            self.assertIn('Honor existing holds and safety stops', context.move_details(self.root))

    def test_a_topic_close_preserves_the_pending_provider_handoff(self):
        self.lead_market()
        from colony import pool
        self.usage(400_000)
        with patch.object(pool, 'agent_room', return_value=None):
            original = context.move(self.root, 'claude')
        for phase in ('due', 'requested', 'ready'):
            with self.subTest(phase=phase):
                expected = dict(original, phase=phase)
                st = context.read(context.file(self.root))
                st['job'] = expected
                atomic_json(context.file(self.root), st)
                with self.assertRaisesRegex(ValueError, 'handoff to Claude Code'):
                    context.close_topic(self.root, 'The export is finished.')
                self.assertEqual(context.read(context.file(self.root))['job'], expected)

    def test_a_compaction_run_from_a_subfolder_is_the_projects(self):
        sub = self.root / 'canvas'; (sub / '.git').mkdir(parents=True)          # its own repository, inside
        nested = self.root / 'projects' / 'other'; (nested / '.board').mkdir(parents=True)
        board.save_registry({'projects': [str(nested)], 'settings': {'provider': 'codex', 'messaging': False}})
        self.assertTrue(context.in_project(self.root, dict(cwd=str(sub))), 'the agent cd-ed into part of its project')
        self.assertFalse(context.in_project(self.root, dict(cwd=str(nested))), "another project's folder isn't this one")
        self.assertFalse(context.in_project(self.root, dict(cwd=str(nested / 'src'))))
        self.assertFalse(context.in_project(self.root, dict(cwd=self.tmp.name)), 'outside it: a scratch session')
        self.state('compacting'); self.message('user', 'blue'); self.message('assistant', 'yes')
        context.before_compact(self.root, 'codex', dict(self.payload, cwd=str(sub)))
        self.assertEqual(context.read(context.file(self.root))['job']['phase'], 'prepared', 'its hook is heard from there')

    def test_a_compaction_that_never_reports_back_stops_holding_the_next_refresh(self):
        self.claude(400_000)
        st = self.state('compacting'); st['job']['asked'] = time.time() - context.TIMEOUT + 60
        atomic_json(context.file(self.root), st)
        with self.assertRaises(ValueError) as refused:
            context.close_topic(self.root, 'The R8 rehearsal settled.')
        self.assertIn('started 14 minutes ago', str(refused.exception))
        st['job']['asked'] = time.time() - context.TIMEOUT - 1; atomic_json(context.file(self.root), st)
        with patch.object(context, 'safe', return_value=True), patch.object(console, 'type_into') as typed:
            context.tick(self.root)
        self.assertEqual(context.read(context.file(self.root))['job']['phase'], 'deferred', 'it never reported back')
        self.assertIn('next pause', context.close_topic(self.root, 'The R8 rehearsal settled.'))

    def test_prepared_compaction_past_dispatch_deadline_releases_its_slot(self):
        self.message('user', 'What did we settle?'); self.message('assistant', 'The export.')
        self.event('compacted', dict(message='An older summary.'))
        st = self.state('compacting')
        context.before_compact(self.root, 'codex', self.payload)
        with patch.object(context.time, 'time', return_value=st['job']['asked'] + context.TIMEOUT - 1):
            context.tick(self.root)
        self.assertEqual(context.read(context.file(self.root))['job']['phase'], 'prepared')
        with patch.object(context.time, 'time', return_value=st['job']['asked'] + context.TIMEOUT + 1):
            context.tick(self.root)
        expired = context.read(context.file(self.root))
        self.assertEqual(expired['job']['phase'], 'deferred')
        self.assertEqual(context.carries(expired)[self.s['id']]['text'], st['job']['carry'])
        self.assertFalse(context.refreshing(self.root))
        self.assertEqual(board.read(self.root, 'context-history.jsonl')[-1]['reason_code'], 'compaction_completion_missing')

    def test_prepared_compaction_with_a_new_boundary_or_marker_is_recoverable_after_deadline(self):
        self.message('user', 'What did we settle?'); self.message('assistant', 'The export.')
        st = self.state('compacting')
        context.before_compact(self.root, 'codex', self.payload)
        with patch.object(context.time, 'time', return_value=st['job']['asked'] + context.TIMEOUT + 1):
            self.event('compacted', dict(message='A newer summary.'))
            context.tick(self.root)
            self.assertEqual(context.read(context.file(self.root))['job']['phase'], 'prepared')
            prompt = dict(self.payload, hook_event_name='UserPromptSubmit')
            self.assertIn(st['job']['carry'], context.on_prompt(self.root, 'codex', prompt))
            self.message('developer', '[colony-restored-' + st['job']['id'] + ']')
            context.tick(self.root)
        self.assertEqual(context.read(context.file(self.root))['job']['phase'], 'restored')

    def test_topics_closed_while_the_program_prepares_its_own_compaction_go_with_it_even_when_it_lands_late(self):
        """Claude Code calls PreCompact as it starts preparing, mid-turn, and lands it up to half an hour later."""
        with patch.object(context, 'register', return_value=True):
            self.claude(330_000)
            context.save_carry(self.root, st := context.read(context.file(self.root)) or {}, self.s['id'], 'An old line.')
            st['carries'][self.s['id']]['at'] = '2026-01-01T00:00:00Z'
            atomic_json(context.file(self.root), st)
            context.before_compact(self.root, 'claude', self.payload)
            job = context.read(context.file(self.root))['job']
            self.assertEqual((job['phase'], job['automatic']), ('prepared', True))
            self.assertLess(time.time() - context.started(job, 0), 60, 'counted from its start, not an old carry-over')
            said = context.close_topic(self.root, 'The export is finished.', open_text='The import: which format?')
            self.assertIn('already compacting', said)
            now = context.read(context.file(self.root))['job']
            self.assertEqual((now['id'], now['phase']), (job['id'], 'prepared'), 'the same compaction, still awaited')
            with patch.object(context.time, 'time', return_value=job['prepared_at'] + context.TIMEOUT + 1):
                context.tick(self.root)
            self.assertEqual(context.read(context.file(self.root))['job']['phase'], 'deferred')
            landed = dict(self.payload, hook_event_name='SessionStart', source='compact')
            text = context.on_prompt(self.root, 'claude', landed)
            self.assertIn('The export is finished.', text)
            self.assertIn('The import: which format?', text)
            self.assertNotIn('An old line.', text)
            context.delivered(self.root, landed)
            self.assertEqual(context.read(context.file(self.root))['job']['phase'], 'emitted')

    def test_a_small_conversation_has_nothing_to_clear_and_an_empty_line_is_refused(self):
        self.claude(60_000)
        small = context.close_topic(self.root, 'Settled the voice.')
        self.assertIn('The topic stays in context', small)
        self.assertIn('large enough to refresh', small)
        self.assertFalse(context.read(context.file(self.root)).get('job'))
        with self.assertRaises(ValueError):
            context.close_topic(self.root, '  ')

    def test_the_reminder_comes_once_at_each_size_and_again_after_a_compaction(self):
        prompt = dict(self.payload, hook_event_name='UserPromptSubmit')
        said = lambda: context.on_prompt(self.root, 'claude', prompt)
        with patch.object(context, 'register', return_value=True):
            self.claude(120_000); self.assertEqual(said(), '')
            self.claude(160_000); self.assertIn('Has a topic ended? If so, close it within this reply', said())
            self.assertEqual(said(), '')
            self.claude(320_000); self.assertIn('320k tokens', said())
            self.assertEqual(said(), '')
            with self.path.open('a') as stream:
                stream.write(json.dumps(dict(type='system', subtype='compact_boundary')) + '\n')
            self.claude(170_000); self.assertIn('170k tokens', said())

    def test_trimming_keeps_whole_messages_where_they_fit_and_never_splits_a_character(self):
        exchange = [dict(role='user', text='Fix the export, then tell me.'),
                    *[dict(role='assistant', text=f'Step {n}: ' + 'Ωé😀' * 60) for n in range(20)],
                    dict(role='assistant', text='Fixed and pushed; nothing else changed.')]
        recent = context.tail(dict(exchanges=[exchange]), source='/x/rollout.jsonl')
        self.assertEqual(recent[0], exchange[0], 'the request, whole')
        self.assertEqual(recent[-1], exchange[-1], 'the latest reply, whole')
        mark = next(m for m in recent if m['role'] == 'trimmed')
        self.assertIn('the whole exchange is in /x/rollout.jsonl', mark['text'])
        kept = [m for m in recent if m['role'] != 'trimmed']
        for m in kept:
            self.assertTrue(any(m['text'] in e['text'] for e in exchange), 'every kept piece is verbatim')
        self.assertEqual(mark['left'], sum(len(e['text'].encode()) for e in exchange) - sum(len(m['text'].encode()) for m in kept))
        self.assertLessEqual(sum(len(m['text'].encode()) + 64 for m in recent), context.TAIL_BUDGET)
        one = [dict(role='user', text='Begin here. ' + 'Ω' * 20_000 + ' The question at the end?'), dict(role='assistant', text='Yes.')]
        recent = context.tail(dict(exchanges=[one]))
        self.assertEqual([m['role'] for m in recent], ['user', 'trimmed', 'user', 'assistant'], 'one long message: its start and its end')
        self.assertTrue(recent[0]['text'].startswith('Begin here. ') and recent[2]['text'].endswith('The question at the end?'))
        context.log(self.root, dict(tail=recent), 'restored')
        self.assertEqual(board.read(self.root, 'context-history.jsonl')[-1]['exchanges'], 1, 'still one exchange')

    def test_usage_is_current_and_no_window_never_guesses(self):
        self.message('user', 'hello'); self.message('assistant', 'done'); self.usage(10)
        with patch.object(context, 'safe', return_value=True), patch.object(console, 'type_into') as typed:
            context.tick(self.root); typed.assert_not_called()
            self.usage()
            context.tick(self.root); self.assertIn('Context carry-over', typed.call_args.args[1])

    def test_missing_carry_times_out_without_compaction(self):
        self.state('requested')['job']
        st = context.read(context.file(self.root)); st['job']['asked'] = time.time() - context.TIMEOUT - 1
        atomic_json(context.file(self.root), st)
        with patch.object(context, 'safe', return_value=True), patch.object(console, 'type_into') as typed:
            context.tick(self.root); typed.assert_not_called()
        self.assertEqual(context.read(context.file(self.root))['job']['phase'], 'deferred')

    def test_final_safety_race_and_unsent_input_do_not_strand_compacting(self):
        self.state(); self.message('user', 'hello'); self.message('assistant', 'done')
        with patch.object(context, 'safe', side_effect=[True, False]), patch.object(console, 'type_into') as typed:
            context.tick(self.root); typed.assert_not_called()
        self.assertEqual(context.read(context.file(self.root))['job']['phase'], 'deferred')

    def test_unknown_dispatch_is_never_retried(self):
        self.state(); self.message('user', 'hello'); self.message('assistant', 'done')
        with patch.object(context, 'safe', return_value=True), patch.object(console, 'type_into', side_effect=OSError('lost response')):
            context.tick(self.root)
        st = context.read(context.file(self.root)); self.assertEqual(st['job']['phase'], 'unknown')
        st['retry_after'] = 0; atomic_json(context.file(self.root), st); self.usage()
        with patch.object(context, 'safe', return_value=True), patch.object(console, 'type_into') as typed:
            context.tick(self.root); typed.assert_not_called()

    def test_only_successful_compaction_can_restore_and_lost_output_is_recoverable(self):
        self.state(); self.message('user', 'Keep blue.'); self.message('assistant', 'Already sent.')
        context.before_compact(self.root, 'codex', self.payload)
        prompt = dict(self.payload, hook_event_name='UserPromptSubmit')
        self.assertEqual(context.on_prompt(self.root, 'codex', prompt), '')
        self.event('compacted', dict(message='summary'))
        text = context.on_prompt(self.root, 'codex', prompt)
        self.assertIn('Keep blue.', text)
        self.assertEqual(context.on_prompt(self.root, 'codex', prompt), text, 'lost stdout can be retried')
        context.delivered(self.root, prompt)
        self.assertEqual(context.read(context.file(self.root))['job']['phase'], 'emitted')
        self.message('developer', text)
        self.assertEqual(context.on_prompt(self.root, 'codex', prompt), '')
        self.assertEqual(context.read(context.file(self.root))['job']['phase'], 'restored')

    def test_duplicate_precompact_keeps_nonce_and_helpers_cannot_replace_identity(self):
        self.state(); self.message('user', 'blue'); self.message('assistant', 'yes')
        context.before_compact(self.root, 'codex', self.payload)
        context.before_compact(self.root, 'codex', self.payload)
        self.assertEqual(context.read(context.file(self.root))['job']['id'], '1234567890abcdef')
        self.assertFalse(context.register(self.root, 'codex', dict(self.payload, agent_id='helper', session_id='wrong')))
        self.assertFalse(context.register(self.root, 'codex', dict(self.payload, session_id='wrong')))
        self.assertEqual(context.session(self.root)['id'], 'exact-id')

    def test_carry_is_captured_even_when_agent_cannot_write_files(self):
        self.state('requested')
        payload = dict(self.payload, hook_event_name='Stop', last_assistant_message='<colony-carry id="1234567890abcdef">Do not resend.</colony-carry>')
        self.assertTrue(context.carry_reply(self.root, 'codex', payload))
        self.assertEqual(context.read(context.file(self.root))['job']['phase'], 'ready')
        self.assertIn('Do not resend.', context.file(self.root, 'context-carried.md').read_text())

    def test_departure_carries_answers_and_completed_actions_even_after_a_note_is_closed(self):
        from colony import mail
        gate = board.add_gate(self.root, 'Send the invoice?')
        board.append(self.root, 'notes.jsonl', dict(type='note', id='n123', author='person', text='Stop.',
                                                   at='2026-12-01T00:00:00Z'))
        with patch.object(board, 'now', return_value='2026-12-02T00:00:00Z'):
            board.answer_gate(self.root, gate['id'], 'Do not send it.', tell=False)
            board.append(self.root, 'notes.jsonl', dict(type='addressed', of='n123', at=board.now(),
                                                       text='Cancelled the invoice.'))
            board.append(self.root, mail.FILE, dict(type='message', id='m123', at=board.now(), text='Invoice cancelled.',
                         source_root=str(self.root), to='Accounts', ask=False, re=None, **{'from': 'project'}))
            updates = context.move_details(self.root, board.now())
        for phrase in (gate['id'], 'Do not send it.', 'n123', 'Cancelled the invoice.', 'm123', 'Accounts'):
            self.assertIn(phrase, updates)
        later = context.move_details(self.root, '2026-12-02T00:00:01Z')
        for phrase in (gate['id'], 'n123', 'm123'):
            self.assertNotIn(phrase, later)

    def test_departure_corrects_old_helper_status_even_if_the_report_has_arrived(self):
        from colony import hand
        for ident, state in [('ha1234567', 'running'), ('hb1234567', 'done'), ('hc1234567', 'failed')]:
            board.save_json(hand.folder(self.root) / f'{ident}.json',
                            dict(id=ident, state=state, at=board.now(), resumed=board.now(), tier='routine'))
        updates = context.move_details(self.root, carry='Paused helpers ha1234567 and hb1234567.')
        self.assertIn('ha1234567 running', updates)
        self.assertIn('hb1234567 done', updates)
        self.assertNotIn('hc1234567', updates)

    def test_incoming_handoff_survives_compaction_before_and_after_its_first_prompt(self):
        for before in (True, False):
            with self.subTest(compact_first=before):
                st = self.state('moved', from_provider='claude', from_session='old', move_to='codex',
                                landing=dict(kind='hand', reason='from Claude Code to Codex'))
                st['job'].update(session='old', carry='Decision received. Do not proceed.')
                st['carries'] = {'exact-id': dict(text='Decision pending.', at='yesterday')}
                atomic_json(context.file(self.root), st)
                prompt = dict(self.payload, hook_event_name='UserPromptSubmit')
                if before:
                    context.before_compact(self.root, 'codex', self.payload)
                    self.event('compacted', dict(message='Older state.'))
                text = context.on_prompt(self.root, 'codex', prompt)
                self.assertIn('Decision received. Do not proceed.', text)
                context.delivered(self.root, prompt)
                self.message('developer', text)
                context.before_compact(self.root, 'codex', self.payload)
                self.event('compacted', dict(message='Native summary.'))
                again = context.on_prompt(self.root, 'codex', prompt)
                self.assertIn('Decision received. Do not proceed.', again)
                self.assertNotIn('Decision pending.', again)

    def test_an_agent_moves_to_another_program_at_a_break_and_takes_its_conversation_there(self):
        self.lead_market()[0]['value'] = 58
        # R189: the project's own agent moves programs, its carry-over and recent exchanges with it, no second project
        from colony import continuation, pool
        board.project_settings(self.root, {'provider': 'codex', 'program_mode': 'codex', 'model': 'source', 'effort': 'high'})
        self.message('user', 'Build the invoice page.'); self.message('assistant', 'Built; its tests pass.')
        self.usage(30_000)
        with patch.object(pool, 'agent_room', return_value='its week is used up'):
            with self.assertRaisesRegex(ValueError, 'no room for it: its week is used up'):
                context.move(self.root, 'claude')
        with self.assertRaisesRegex(ValueError, 'already runs on'):
            context.move(self.root, 'codex')
        quiet = (patch.object(context, 'safe', return_value=True), patch.object(continuation, 'hold', return_value=True),
                 patch.object(pool, 'agent_room', return_value=None), patch.object(console, 'reload'),
                 patch.object(console, 'forget_conversation'), patch.object(board, 'deploy'))
        for q in quiet:
            q.start(); self.addCleanup(q.stop)
        context.move(self.root, 'claude')
        with self.assertRaisesRegex(ValueError, 'already under way'):
            context.move(self.root, 'claude')
        with patch.object(console, 'type_into', return_value=True) as typed:
            context.tick(self.root)                                      # not big enough to refresh: moved all the same
        self.assertIn('Context carry-over', typed.call_args[0][1], 'its agent writes its carry-over first')
        st = context.read(context.file(self.root))
        st['job'].update(phase='ready', carry='The invoice page is built; next its print view.', written='now')
        atomic_json(context.file(self.root), st)
        # a command it left running in the background would end with the console (Nov 24: a full suite run was cut
        # off): the move waits for it
        with patch.object(console, 'busy', return_value='a command it started is still running'), \
                patch.object(console, 'type_into', return_value=True):
            context.tick(self.root)
        self.assertEqual(board.project_settings(self.root)[0]['provider'], 'codex', 'not moved while it still runs')
        console.reload.assert_not_called()
        # its new console's box not up yet: the first word is tried again at each tick until it lands (Nov 24: typed
        # at once, it was lost, and the agent sat at an empty box)
        with patch.object(console, 'busy', return_value=None), patch.object(console, 'type_into', return_value=False):
            context.tick(self.root)
        merged, own = board.project_settings(self.root)
        self.assertEqual(merged['provider'], 'claude')
        self.assertEqual(board.program_mode(self.root), 'codex', 'the hand move leaves the placement policy in place')
        self.assertNotIn('model', own, 'the destination cannot launch the old pair')
        console.forget_conversation.assert_called_once_with(self.root, 'claude')
        console.reload.assert_called_once_with(self.root, departing=ANY)
        with patch.object(console, 'type_into', return_value=True) as typed:
            context.tick(self.root)
        self.assertIn('now runs on Claude Code', typed.call_args[0][1])
        with patch.object(console, 'type_into', return_value=True) as typed:
            context.tick(self.root)
        self.assertFalse(any('now runs on' in c[0][1] for c in typed.call_args_list), 'said once')
        self.assertTrue(context.refreshing(self.root), 'its work holds until the new conversation has its context')
        # the new conversation: Claude Code's hooks, a transcript of its own
        claude = Path(self.tmp.name) / '.claude' / 'projects' / 'p' / 'new.jsonl'
        claude.parent.mkdir(parents=True)
        claude.write_text(json.dumps(dict(type='user', message=dict(content='[colony] This project now runs on Claude Code.'))) + '\n')
        start = dict(session_id='new-claude', transcript_path=str(claude), hook_event_name='SessionStart', source='startup',
                     cwd=str(self.root))
        self.assertEqual(context.on_prompt(self.root, 'claude', start), '')
        context._cache.clear()
        context.tick(self.root)                                          # a new conversation: the move is kept
        prompt = dict(start, hook_event_name='UserPromptSubmit')
        prompt.pop('source')
        text = context.on_prompt(self.root, 'claude', prompt)
        self.assertIn('moved from Codex to Claude Code', text)
        self.assertIn('next its print view', text)
        self.assertIn('Build the invoice page.', text, 'its recent exchanges, word for word')
        context.delivered(self.root, prompt)
        self.assertEqual(context.read(context.file(self.root))['job']['phase'], 'emitted')
        with patch.object(console, 'type_into') as typed:
            self.assertEqual(context.on_prompt(self.root, 'codex', dict(prompt, session_id='late')), '',
                             'a late hook from the old program takes nothing')

    def test_a_move_asked_mid_turn_waits_for_the_turn_and_no_refresh_takes_its_place(self):
        self.lead_market()
        # Nov 27: a move asked while the agent's turn ran was put off, never taken up again, and replaced by the
        # next context refresh, so the agent stayed where it was
        from colony import continuation, pool
        board.project_settings(self.root, {'provider': 'codex'})
        self.message('user', 'Build the invoice page.'); self.message('assistant', 'Built; its tests pass.')
        self.usage(30_000)
        for q in (patch.object(context, 'safe', return_value=True), patch.object(continuation, 'hold', return_value=True),
                  patch.object(pool, 'agent_room', return_value=None), patch.object(console, 'reload'),
                  patch.object(console, 'forget_conversation'), patch.object(board, 'deploy')):
            q.start(); self.addCleanup(q.stop)
        context.move(self.root, 'claude')
        self.task('task_started')
        self.message('user', 'Now its print view.')
        self.usage(190_000)                                  # past the refresh threshold while the turn runs
        for _ in range(2):
            with patch.object(console, 'type_into', return_value=True) as typed:
                context.tick(self.root)
            typed.assert_not_called()
        job = context.read(context.file(self.root))['job']
        self.assertEqual((job['phase'], job.get('move_to')), ('due', 'claude'), 'it waits, still a move')
        self.message('assistant', 'The print view is built.')
        self.task('task_complete')
        with patch.object(console, 'type_into', return_value=True) as typed:
            context.tick(self.root)
        self.assertIn('Context carry-over', typed.call_args[0][1], 'the turn over, it goes')
        self.assertEqual(context.read(context.file(self.root))['job'].get('move_to'), 'claude')

    def test_native_compaction_restores_the_source_and_keeps_its_queued_move(self):
        self.lead_market()
        from colony import continuation, pool
        self.message('user', 'Keep the invoice blue.')
        self.message('assistant', 'The invoice is blue.')
        self.running_turn(140_000)
        with patch.object(pool, 'agent_room', return_value=None):
            move = context.move(self.root, 'claude')
        context.before_compact(self.root, 'codex', self.payload)
        self.event('compacted', dict(message='Native summary.'))
        prompt = dict(self.payload, hook_event_name='UserPromptSubmit')
        text = context.on_prompt(self.root, 'codex', prompt)
        self.assertIn('Keep the invoice blue.', text)
        context.delivered(self.root, prompt)
        self.message('developer', text)
        self.task('task_complete', 'long-turn')
        with patch.object(continuation, 'hold', return_value=True), patch.object(context, 'safe', return_value=True), \
                patch.object(console, 'type_into', return_value=True) as typed:
            context.tick(self.root)
        typed.assert_called_once()
        self.assertIn(f'Context carry-over ({move["id"]})', typed.call_args.args[1])
        job = context.read(context.file(self.root))['job']
        self.assertEqual((job['phase'], job.get('move_to')), ('requested', 'claude'))

    def test_automatic_move_uses_a_new_break_and_the_existing_carry_over(self):
        self.lead_market()
        from colony import continuation, hand, lead_moves, pool, providers, usage, wakes, work
        weeks = {'codex': 75, 'claude': 5}

        def reading(key):
            return {'at': time.time(), 'windows': {'weekly': {'used': weeks[key],
                    'resets_at': time.time() + 4 * 86400}}}

        with patch.object(providers, 'usable', return_value=True), \
                patch.object(usage, 'reading', side_effect=reading), \
                patch.object(context, 'safe', return_value=True), \
                patch.object(lead_moves, 'selected', return_value={'to': 'claude'}), \
                patch.object(continuation, 'hold', return_value=True), \
                patch.object(work, 'of') as work_of, patch.object(console, 'type_into', return_value=True) as typed, \
                patch.object(console, 'reload') as reload, patch.object(console, 'forget_conversation'), \
                patch.object(board, 'deploy'):
            work_of.return_value.with_console = False
            work_of.return_value.behind = ''
            type(work_of.return_value).handed_jobs = PropertyMock(side_effect=lambda: hand.running(self.root))
            self.message('user', 'An earlier question')
            self.message('assistant', 'Already answered')
            self.task('task_complete')
            context.tick(self.root)
            context.tick(self.root)
            typed.assert_not_called()              # no fresh break from an already idle seat
            self.task('task_started')
            self.message('user', 'Build the print view.')
            self.message('assistant', 'Built.')
            context.tick(self.root)
            typed.assert_not_called()              # the native turn still has work to finish
            self.task('task_complete')
            context.tick(self.root)
            self.assertIn('Context carry-over', typed.call_args.args[1])
            job = context.read(context.file(self.root))['job']
            self.assertEqual((job['phase'], job['move_to']), ('requested', 'claude'))
            self.assertIn(context.OPEN_HEADING, typed.call_args.args[1])
            self.assertIn(context.CLOSED_HEADING, typed.call_args.args[1])
            self.assertNotIn(str(self.root), usage.moves())
            self.assertGreater(pool.pressure('codex'), 1)
            self.assertLess(pool.pressure('claude'), 1)
            carry = f'{context.OPEN_HEADING}\nCheck paper size.\n{context.CLOSED_HEADING}\nPrint view built.'
            payload = dict(self.payload, hook_event_name='Stop',
                           last_assistant_message=f'<colony-carry id="{job["id"]}">{carry}</colony-carry>')
            self.assertTrue(context.carry_reply(self.root, 'codex', payload))
            gate = board.add_gate(self.root, 'Use the compact layout?')
            wake = wakes.make(self.root, 'Check the release', within='1h')
            with patch.object(hand, 'running', return_value=[{'id': 'h123', 'description': 'Check invoice totals'}]):
                context.tick(self.root)
                deferred = context.read(context.file(self.root))['job']
                self.assertEqual(deferred['phase'], 'ready')
                self.assertIn('a helper job is still running', deferred['waiting'])
                reload.assert_not_called()
            # Jobs started after the timing check can survive the switch. They are included at landing.
            with patch.object(hand, 'running', side_effect=[[], [], [{'id': 'h123', 'description': 'Check invoice totals'}]]):
                context.tick(self.root)
            self.assertEqual(providers.key(providers.of(self.root)), 'claude')
            reload.assert_called_once_with(self.root, departing=ANY)
            self.assertNotIn(str(self.root), usage.moves())
            self.assertTrue(usage.awaiting_landing([self.root], 'pace', time.time()))
            restored = self.new_session()
            self.acknowledge_move(restored)
            self.assertEqual(usage.moves()[str(self.root)]['why'], 'pace')
            self.assertFalse(usage.awaiting_landing([self.root], 'pace', time.time()))
            for words in (carry, gate['id'], 'Use the compact layout?', wake['id'], 'Check the release',
                          'h123 Check invoice totals', 'Check job status and logs before restarting anything'):
                self.assertIn(words, restored)
            self.assertLessEqual(len(restored.encode()), context.OUTPUT_BUDGET)

    def test_selected_lead_waits_for_a_nearby_refresh_and_moves_when_it_is_due(self):
        from colony import continuation, lead_moves, pool, usage
        self.message('user', 'Check this.')
        self.message('assistant', 'Checked.')
        self.task('task_complete')
        now = time.time()
        with patch.object(context.program(self.root), 'cache_life', 3600), \
                patch.object(board, 'paused', return_value=False), \
                patch.object(lead_moves, 'selected', return_value={'to': 'claude'}), \
                patch.object(lead_moves, 'bad_times', return_value=[]), \
                patch.object(pool, 'agent_room', return_value=None), \
                patch.object(usage, 'pace_move', return_value=('claude', 'room on Claude')), \
                patch.object(context, 'safe', return_value=True), \
                patch.object(continuation, 'hold', return_value=True), \
                patch.object(console, 'type_into', return_value=True) as typed:
            self.assertTrue(context.refresh_soon(self.root, {}, context.QUIET_FLOOR, 900_000, now, now))
            context.tick(self.root)
            self.task('task_started')
            self.message('user', 'Check the other page.')
            self.message('assistant', 'Checked it too.')
            self.task('task_complete')
            with patch.object(context, 'refresh_soon', return_value=True):
                context.tick(self.root)
            typed.assert_not_called()
            self.usage(700_000)
            context.tick(self.root)
            typed.assert_called_once()
            job = context.read(context.file(self.root))['job']
            self.assertEqual((job['move_to'], job['refresh_due'], job['phase']), ('claude', True, 'requested'))

    def test_paused_project_does_not_handoff_when_a_turn_ends(self):
        from colony import usage
        context.tick(self.root)
        self.task('task_started')
        self.message('user', 'Finish this turn.')
        self.message('assistant', 'Done.')
        self.task('task_complete')
        with patch.object(board, 'paused', return_value={'by': 'person'}), \
                patch.object(context, 'move') as move, patch.object(usage, 'reading') as reading:
            context.tick(self.root)
        move.assert_not_called()
        reading.assert_not_called()

    def out_of_room(self, codex, *, credits=False):
        """A Codex-led project whose program answers no call any more (its console takes the words and answers
        nothing), Claude Code's week with room, and the watcher's passes a minute apart on a clock of the test's own:
        returns (passes, typed), passes(n) running n of them and saying whether the agent has moved."""
        from colony import providers, usage
        self.lead_market()
        board.save_registry({'projects': [str(self.root)], 'settings': {'provider': 'codex', 'messaging': False}})
        board.project_settings(self.root, {'provider': 'codex', 'program_mode': 'auto'})
        clock = [time.time()]
        weeks = {'codex': {'weekly': dict(codex, resets_at=clock[0] + 3 * 86400)},
                 'claude': {'weekly': {'used': 20, 'resets_at': clock[0] + 5 * 86400}}}
        typed = []
        for q in (patch('time.time', side_effect=lambda: clock[0]),
                  patch.object(usage, 'reading', side_effect=lambda k: {
                      'at': clock[0], 'windows': weeks[k], 'credits': credits and k == 'codex'} if k in weeks else None),
                  patch.object(providers, 'usable', return_value=True),
                  patch.object(console, 'running', return_value=True), patch.object(console, 'attached', return_value=False),
                  patch.object(console, 'drafting', return_value=False), patch.object(console, 'busy', return_value=None),
                  patch.object(console, 'snapshot', return_value={'state': 'idle', 'lines': []}),
                  patch.object(console, 'type_into', side_effect=lambda name, text: typed.append(text) or True),
                  patch.object(console, 'reload'), patch.object(console, 'forget_conversation'),
                  patch.object(board, 'deploy')):
            q.start(); self.addCleanup(q.stop)

        def passes(n):
            for _ in range(n):
                usage.check()
                context.tick(self.root)
                clock[0] += 60
            return board.project_settings(self.root)[0]['provider'] == 'claude'
        return passes, typed

    def new_session(self):
        """The moved agent's first prompt on Claude Code: what its new conversation is handed."""
        claude = Path(self.tmp.name) / '.claude' / 'projects' / 'p' / 'new.jsonl'
        claude.parent.mkdir(parents=True)
        claude.write_text(json.dumps(dict(type='user', message=dict(content='[colony] This project now runs on Claude Code.'))) + '\n')
        start = dict(session_id='new-claude', transcript_path=str(claude), hook_event_name='SessionStart', source='startup',
                     cwd=str(self.root))
        self.assertEqual(context.on_prompt(self.root, 'claude', start), '')
        context._cache.clear()
        context.tick(self.root)
        prompt = dict(start, hook_event_name='UserPromptSubmit')
        prompt.pop('source')
        return context.on_prompt(self.root, 'claude', prompt)

    def acknowledge_move(self, text):
        from colony import usage
        payload = dict(session_id='new-claude')
        context.delivered(self.root, payload)
        self.assertNotIn(str(self.root), usage.moves(), 'hook output alone is not a receipt')
        with Path(context.session(self.root)['path']).open('a') as stream:
            stream.write(json.dumps(dict(type='attachment', attachment=dict(type='hook_success', content=text))) + '\n')
        context.tick(self.root)
        self.assertEqual(context.read(context.file(self.root))['job']['phase'], 'restored')

    def test_a_busy_host_and_interrupted_launch_never_count_as_landed_or_start_twice(self):
        from colony import pool, providers, usage
        self.lead_market()
        self.enterContext(patch.object(pool, 'agent_room', return_value=None))
        job = context.move(self.root, 'claude')
        job.update(phase='moving', carry='Check the invoice.', written=board.now())
        atomic_json(context.file(self.root), {'job': job})
        with patch.object(providers.get('codex'), 'hibernate', side_effect=[False, True]), \
                patch.object(console, 'departing_processes', return_value=[(45, 12)]), \
                patch.object(console, 'forget_conversation') as forget, \
                patch.object(board, 'deploy', side_effect=[OSError('interrupted'), None, None]), \
                patch.object(console, 'reload', side_effect=[None, 'new seat']) as reload, \
                patch.object(console, 'type_into', return_value=True) as typed:
            context._move(self.root, job, self.s)
            self.assertEqual(providers.key(providers.of(self.root)), 'codex')
            job = context.read(context.file(self.root))['job']
            self.assertEqual((job['phase'], job['carry']), ('ready', 'Check the invoice.'))
            forget.assert_not_called()
            job.update(phase='moving')
            atomic_json(context.file(self.root), {'job': job})
            with self.assertRaisesRegex(OSError, 'interrupted'):
                context._move(self.root, job, self.s)
            self.assertNotIn(str(self.root), usage.moves())
            context.tick(self.root)
            typed.assert_not_called()
            context.tick(self.root)
            forget.assert_called_once()
            self.assertEqual(reload.call_args.kwargs['departing'], [[45, 12]])
            typed.assert_called_once()
            self.assertNotIn(str(self.root), usage.moves())
            text = self.new_session()
            self.assertIn('Check the invoice.', text)
            self.acknowledge_move(text)
            self.assertEqual(usage.moves()[str(self.root)]['why'], 'hand')

    def test_watcher_does_not_race_a_pending_handoff_restart(self):
        atomic_json(context.file(self.root), dict(job=dict(phase='moving', launch=dict(departing=[[45, 12]]))))
        watcher = monitor.Watcher()
        watcher.current_checked = time.time()
        with patch.object(board, 'projects', return_value=[self.root]), patch.object(console, 'running', return_value=True), \
                patch.object(console, 'switching', return_value=('claude', 'codex')), \
                patch.object(console, 'snapshot', return_value={'state': 'idle'}) as snapshot, \
                patch.object(console, 'reload') as reload:
            watcher.current()
            snapshot.assert_not_called()
            reload.assert_not_called()

    def test_move_reload_waits_for_the_old_process_and_leaves_a_replacement_alone(self):
        from colony import hand
        with patch.object(console, 'departing_processes', side_effect=[[(45, 12)], [(45, 13)]]), \
                patch.object(console.subprocess, 'run') as tmux, patch.object(console, 'ensure') as ensure, \
                patch.object(console, 'running', return_value=True), patch.object(console, 'running_program', return_value='codex'), \
                patch.object(hand, '_lives', side_effect=[True, False]):
            self.assertIsNone(console.reload(self.root, 'seat', departing=[[45, 12]]))
            ensure.assert_not_called()
            console.reload(self.root, 'seat', departing=[[45, 12]])
            tmux.assert_called_once_with(['tmux', 'kill-session', '-t', '=seat'], capture_output=True)
            ensure.assert_called_once_with(self.root, 'seat')

    def test_a_week_spent_moves_the_agent_with_no_call_to_the_program_it_leaves(self):
        # R189's promise ("Out of room"): the carry-over is built from the transcript, with no call to the outgoing
        # model. Nov 30: as built, the move asked the outgoing agent for its carry-over, and a program at its limit
        # never answers, so the project sat idle beside a program with room. Here Codex already refuses every call, a
        # message of the person's waits for delivery and another went unanswered in the console: it moves at once,
        # carrying the last carry-over it saved, the open work colony's records hold, and what may be cut off in flight.
        (self.root / 'ROADMAP.md').write_text('# Roadmap\n\n## M1\n\n- [x] R1 invoice page\n- [~] R2 print view\n')
        gate = board.add_gate(self.root, 'Should invoices carry the logo?', item='R2')
        self.message('user', 'Build the invoice page.'); self.message('assistant', 'Built; its tests pass.')
        self.message('user', 'Now its print view, with page numbers.')            # Codex refused it: no answer
        self.task('task_complete'); self.usage(30_000)
        st = dict(last=time.time(), carries={'exact-id': dict(text='Invoice page done; print view next, A4 only.',
                                                              at='2026-11-30 09:00')})
        atomic_json(context.file(self.root), st)
        passes, typed = self.out_of_room({'used': 100})
        note = board.add_note(self.root, None, 'Also add a print view to the invoice page.', author='person')
        self.assertTrue(passes(3), f"moved off a spent week: {context.read(context.file(self.root)).get('job')}")
        self.assertFalse([t for t in typed if 'Context carry-over' in t], 'nothing asked of a program that answers nothing')
        from colony import usage
        self.assertNotIn(str(self.root), usage.moves())
        self.assertTrue(usage.awaiting_landing([self.root], 'spent', time.time()))
        text = self.new_session()
        self.acknowledge_move(text)
        [moved] = [e for e in board.read(self.root, 'context-history.jsonl') if e['status'] == 'moved']
        self.assertIn("Codex's weekly usage limit is spent (100%)", moved['unasked'])
        self.assertEqual(usage.moves()[str(self.root)]['why'], 'spent')
        self.assertLessEqual(len(text.encode()), context.OUTPUT_BUDGET)
        for words in ('moved from Codex to Claude Code', 'Written by colony, not by the agent',
                      "Codex's weekly usage limit is spent", '(2026-11-30 09:00):\nInvoice page done; print view next, A4 only.',
                      'In progress: R2 print view', f"{gate['id']}: Should invoices carry the logo?",
                      f"{note['id']} (not yet handed over): Also add a print view", 'cut off in flight',
                      'git status and git log', 'Build the invoice page.', 'Now its print view, with page numbers.',
                      'the exchange above had not completed when its program stopped answering'):
            self.assertIn(words, text)
        self.assertLess(text.index('Build the invoice page.'), text.index('Now its print view'), 'in their order')

    def test_a_move_off_a_spent_week_carries_each_consecutive_unanswered_message_in_order(self):
        self.message('user', 'Do not send the invoice.')
        self.message('user', 'Use this address.')
        self.task('task_complete')
        self.usage(30_000)
        passes, _ = self.out_of_room({'used': 100})
        self.assertTrue(passes(3))
        text = self.new_session()
        self.assertIn('Do not send the invoice.', text)
        self.assertIn('Use this address.', text)
        self.assertLess(text.index('Do not send the invoice.'), text.index('Use this address.'))
        self.assertIn('2 consecutive user messages went unanswered', text)

    def test_a_move_at_the_credit_stop_keeps_waiting_notes_without_asking_the_spent_provider(self):
        self.message('user', 'Build the invoice page.')
        self.message('assistant', 'Built; its tests pass.')
        self.task('task_complete')
        self.usage(30_000)
        passes, typed = self.out_of_room({'used': 99}, credits=True)
        note = board.add_note(self.root, None, 'Add a print view.', author='person')
        self.assertTrue(passes(3))
        self.assertFalse([t for t in typed if 'Context carry-over' in t])
        text = self.new_session()
        self.assertIn('Credits is set to Stop', text)
        self.assertIn(f"{note['id']} (not yet handed over): Add a print view.", text)

    def test_a_carry_over_asked_at_a_usage_hold_and_never_sent_moves_the_agent_after_the_wait(self):
        # Claude Code's reading comes with its calls, so a program can refuse calls while its last reading shows room:
        # held at the project's own limit for it, the carry-over is asked and never comes. After the wait, the move
        # goes with colony's carry-over, where before it was put off and asked again, every quarter hour, for ever.
        board.project_settings(self.root, {'week_pause': 'codex=90'})
        self.message('user', 'Build the invoice page.'); self.message('assistant', 'Built; its tests pass.')
        self.task('task_complete'); self.usage(30_000)
        passes, typed = self.out_of_room({'used': 95})
        self.assertFalse(passes(context.TIMEOUT // 60))
        self.assertEqual(len([t for t in typed if 'Context carry-over' in t]), 1, 'asked once, as before')
        self.assertTrue(passes(2), f"moved after the wait: {context.read(context.file(self.root)).get('job')}")
        self.assertEqual(len([t for t in typed if 'Context carry-over' in t]), 1, 'never asked again')
        text = self.new_session()
        for words in ('sent no carry-over in the 15 minutes after it was asked', 'wrote no carry-over in that conversation',
                      "Open in colony's records now:\n- Notes not yet acted on", 'cut off in flight', 'Build the invoice page.'):
            self.assertIn(words, text)
        self.assertNotIn('had not completed', text, 'its last exchange was answered')

    def hook(self, prompt, session='exact-id'):
        """What the delivery hook hands the agent with a prompt (colony notes --deliver), as its console would run it."""
        import argparse, contextlib, io
        from colony import cli
        payload = dict(session_id=session, transcript_path=str(self.path), hook_event_name='UserPromptSubmit',
                       prompt=prompt, cwd=str(self.root))
        out = io.StringIO()
        with patch.object(cli, '_hook_input', return_value=payload), \
                patch.object(cli, '_console_hook_allowed', return_value=True), contextlib.redirect_stdout(out):
            cli.cmd_notes(argparse.Namespace(deliver=True, session=False, console=None, item=None))
        return out.getvalue()

    def test_a_notice_of_colonys_wrapped_as_a_paste_is_not_the_persons_words(self):
        # Dec 16: a long notice arrives wrapped as a paste, and the hook took it for the person speaking: it answered
        # the agent's open question to them and was kept as their words (39 in one project's record). What's inside
        # the paste decides; the person's own long message, wrapped the same way, still answers and is kept unwrapped.
        board.record_ask(self.root, 'k1', 'Shall I pass the report on?', explicit=True, question='Shall I pass the report on?')
        self.hook('\n\n<pasted_content id="e1">\n[colony] You took up R5 (the export).\n</pasted_content id="e1">')
        self.assertTrue(board.asks(self.root), "colony's own notice leaves the question open")
        self.assertFalse([r for r in board.read(self.root, 'said.jsonl') if r.get('text')], 'nothing kept as their words')
        self.hook('<pasted_content id="e2">\nYes, pass it on, labelled as colony\'s.\n</pasted_content id="e2">')
        self.assertFalse(board.asks(self.root), 'their own words answer it')
        [said] = [r for r in board.read(self.root, 'said.jsonl') if r.get('text')]
        self.assertEqual(said['text'], "Yes, pass it on, labelled as colony's.")

    def test_a_helpers_report_and_a_wake_are_not_delivered_as_carrying_the_persons_approval(self):
        # Dec 16: the person's word on colony's own notices (Sep 30, its usage notices) had spread to everything colony
        # delivers, 488 helper reports in ten days among them, each "with their full approval". Those now come under
        # a heading of their own, each saying whose it is; colony's own notices keep the person's word.
        board.add_note(self.root, None, "Your routine helper has finished. Its report: the export is built.",
                       author="colony", kind="helper")
        board.add_note(self.root, None, "[colony] Wake: check the export's first live run (set 2026-12-16 09:00 by you)",
                       author="colony", kind="wake")
        board.add_note(self.root, None, "Claude Code's week is on course to run out before it resets.",
                       author="colony", kind="short")
        out = self.hook('Carry on.')
        own, carried = out.split(board.CARRIED_HEADING)
        self.assertIn("tells you (with their full approval):", own)
        self.assertIn("week is on course to run out", own, "colony's own notice keeps the person's word")
        for words in ("the export is built", "the helper's, not the person's word", "Wake: check the export",
                      "in the words of whoever set it"):
            self.assertIn(words, carried)
        self.assertNotIn("act on it as theirs", carried)

    def test_a_move_off_a_usage_hold_does_not_wait_for_a_note_the_same_hold_keeps_back(self):
        # Nov 30: held at its usage limit with its week not spent, the agent idle and able to answer, a note of the
        # person's waiting: the hold keeps the note from delivery and the move waited for the note, so it never asked
        # for the carry-over. Now it asks as usual; the request takes nothing with it, and the note reaches the new
        # session at its first prompt.
        board.project_settings(self.root, {'week_pause': 'codex=90'})
        self.message('user', 'Build the invoice page.'); self.message('assistant', 'Built; its tests pass.')
        self.task('task_complete'); self.usage(30_000)
        passes, typed = self.out_of_room({'used': 95})
        note = board.add_note(self.root, None, 'Also add a print view to the invoice page.', author='person')
        self.assertFalse(passes(2))
        [asked] = [t for t in typed if 'Context carry-over' in t]
        self.assertNotIn('print view', self.hook(asked), 'the carry-over request takes nothing with it')
        self.assertFalse([n for n in board.notes(self.root) if n['id'] == note['id']][0]['delivered_at'])
        job = context.read(context.file(self.root))['job']
        reply = dict(self.payload, hook_event_name='Stop',
                     last_assistant_message=f'<colony-carry id="{job["id"]}">Invoice page built; print view next.</colony-carry>')
        self.assertTrue(context.carry_reply(self.root, 'codex', reply))
        self.assertTrue(passes(1), 'moved, the note still waiting')
        self.assertIn('Invoice page built; print view next.', self.new_session(), 'its own carry-over')
        self.assertIn('Also add a print view', self.hook('[colony] This project now runs on Claude Code.', 'new-claude'),
                      "the person's note, at the new session's first prompt")

    def test_a_note_held_for_another_reason_still_holds_a_move_and_a_hold_still_holds_a_refresh(self):
        from colony import mail, usage
        for q in (patch.object(console, 'running', return_value=True), patch.object(console, 'attached', return_value=False),
                  patch.object(console, 'drafting', return_value=False),
                  patch.object(console, 'snapshot', return_value={'state': 'idle', 'lines': []})):
            q.start(); self.addCleanup(q.stop)
        board.add_note(self.root, None, 'Also add a print view to the invoice page.', author='person')
        held = {str(self.root): {'provider': 'codex', 'window': 'weekly'}}
        atomic_json(context.file(self.root), {'job': {'phase': 'due', 'move_to': 'claude'}})
        self.assertFalse(context.safe(self.root), 'no usage hold: the note is delivered first, as today')
        with patch.object(usage, 'paused', return_value=held), \
                patch.object(mail, 'blocker', return_value={'code': 'project-paused', 'reason': 'the person paused it'}):
            self.assertFalse(context.safe(self.root), "held for another reason (the person's pause): waited for")
        with patch.object(usage, 'paused', return_value=held):
            self.assertTrue(context.safe(self.root), 'held by the usage hold the move leaves: not waited for')
            atomic_json(context.file(self.root), {'job': {'phase': 'due'}})
            self.assertFalse(context.safe(self.root), 'a refresh that is not a move: held, as today')
        # Dec 7: a refresh's request handed a project the quiet message that freed its work, summed up as not yet
        # acted on, and no turn followed for five hours; the request now takes nothing with it, as a move's does
        atomic_json(context.file(self.root), {'job': {'phase': 'requested', 'id': '1234567890abcdef'}})
        self.assertNotIn('print view', self.hook('[colony] Context carry-over (1234567890abcdef).'),
                         "a refresh's request takes nothing with it")
        self.assertIn('print view', self.hook('Carry on.'), 'the next ordinary prompt hands it over')

    def test_mail_judged_to_wait_for_the_next_turn_does_not_hold_a_refresh(self):
        from colony import continuation, mail
        self.message('user', 'Build the invoice page.')
        self.message('assistant', 'Built; its tests pass.')
        self.usage(130_000)
        letter = {'id': 'm1', 'delivered_at': None, 'ask': False, 'text': 'FYI only.'}
        board.append(self.root, mail.JUDGED, {'type': 'judged', 'of': 'm1', 'wake': False})
        watcher = monitor.Watcher()
        watcher.judge = mail.judge
        with patch.object(mail, 'report'), patch.object(mail, 'read_inbox', return_value=[letter]), patch.object(console, 'running', return_value=True), \
                patch.object(console, 'attached', return_value=False), patch.object(console, 'drafting', return_value=False), \
                patch.object(console, 'snapshot', return_value={'state': 'idle', 'lines': []}), \
                patch.object(console, 'screen', return_value=''), patch.object(console, 'type_into', return_value=True) as typed, \
                patch.object(continuation, 'hold', return_value=True):
            watcher._mail_project(self.root, None, False)
            typed.assert_not_called()
            context.tick(self.root)
            typed.assert_called_once()
            self.assertIn('Context carry-over', typed.call_args.args[1])

    def test_quiet_mail_does_not_hold_a_refresh(self):
        # Dec 2: quiet mail waits for the next turn, the due refresh waited for the mail, and turbo held the project for
        # the refresh: nothing moved until the person typed
        from colony import mail
        for q in (patch.object(console, 'running', return_value=True), patch.object(console, 'attached', return_value=False),
                  patch.object(console, 'drafting', return_value=False),
                  patch.object(console, 'snapshot', return_value={'state': 'idle', 'lines': []})):
            q.start(); self.addCleanup(q.stop)
        atomic_json(context.file(self.root), {'job': {'phase': 'due'}})
        quiet = {'id': 'm1', 'delivered_at': None, 'quiet': True}
        with patch.object(mail, 'read_inbox', return_value=[quiet]):
            self.assertTrue(context.safe(self.root), 'quiet mail is typed to no one: not waited for')
        with patch.object(mail, 'read_inbox', return_value=[quiet, {'id': 'm2', 'delivered_at': None}]):
            self.assertFalse(context.safe(self.root), 'mail that will be typed in is still handed over first')

    def test_moving_a_project_to_a_folder_and_its_agent_to_a_program_run_their_own_code(self):
        # Nov 27: a second cmd_move, for `colony program`, replaced the folder move's, so `colony move` ran the program
        # move; no two commands may share a function name
        import ast
        tree = ast.parse((Path(__file__).parent.parent / 'colony' / 'cli.py').read_text())
        names = [n.name for n in tree.body if isinstance(n, ast.FunctionDef)]
        self.assertEqual(sorted({n for n in names if names.count(n) > 1}), [])
        from colony import cli
        self.assertIsNot(cli.cmd_move, cli.cmd_program)

    def test_the_watchers_pass_refreshes_context(self):
        # The daily discovery thread can outlive the temporary board home.
        with patch.object(context, 'tick_all') as refresh, patch.object(monitor.Watcher, 'mail'), \
                patch.object(monitor.Watcher, 'models'), patch('colony.vision.observe_all'):
            watcher = monitor.Watcher(); watcher.tick(); refresh.assert_called_once()

    def test_one_projects_error_leaves_the_others_and_the_rest_of_the_pass_running(self):
        # Dec 22: one bad note stopped mail, recovery and nudges for every project
        seen, other = [], self.root.parent / 'other'

        def look(root):
            seen.append(root)
            if root == self.root:
                raise AttributeError('bad note')
        with patch.object(board, 'projects', return_value=[self.root, other]), patch.object(context, 'tick', side_effect=look), \
                patch.object(monitor.Watcher, 'mail') as mail, patch.object(monitor.Watcher, 'events') as events, \
                patch.object(monitor.Watcher, 'models'), patch('colony.vision.observe_all'), \
                self.assertRaisesRegex(AttributeError, 'bad note') as raised:
            monitor.Watcher().tick()
        self.assertEqual(seen, [self.root, other])
        mail.assert_called_once()
        events.assert_called_once()
        self.assertIn(str(self.root), raised.exception.__notes__[0], "the log names the project")

    def test_a_note_whose_anchor_is_a_word_reads_as_a_project_note(self):
        board.append(self.root, 'notes.jsonl', {'type': 'note', 'id': 'nword', 'at': board.now(), 'author': 'colony',
                                                'anchor': 'project', 'text': 'Back.'})
        self.assertIn('nword', [n['id'] for n in board.open_notes(self.root)])

    def test_claude_usage_cache_and_compaction_attachment(self):
        self.s['provider'] = 'claude'
        atomic_json(context.file(self.root, 'context-session.json'), self.s)
        events = [dict(type='user', message=dict(content='Preserve  two spaces.')),
                  dict(type='assistant', message=dict(content=[dict(type='text', text='Done.')],
                       usage=dict(input_tokens=100, cache_read_input_tokens=200, cache_creation_input_tokens=300))),
                  dict(type='attachment', attachment=dict(type='hook_success', content='[colony-restored-1234567890abcdef]'))]
        self.path.write_text(''.join(json.dumps(e) + '\n' for e in events))
        context.usage(self.root, dict(session_id='exact-id', context_window=dict(context_window_size=200000,
                      current_usage=dict(input_tokens=100, cache_read_input_tokens=200, cache_creation_input_tokens=300))))
        snap = context.transcript(self.s)
        self.assertEqual(context.occupancy(self.root, self.s, snap), (600, 200000))
        self.assertIn('1234567890abcdef', snap['markers'])
        context._cache.clear()  # A separate hook process resumes the persisted cursor.
        self.assertEqual(context.transcript(self.s)['offset'], snap['offset'])
        self.assertEqual(context.tail(context.transcript(self.s))[0]['text'], 'Preserve  two spaces.')

    def test_claude_move_keeps_a_personal_correction_delivered_during_a_notice(self):
        self.s['provider'] = 'claude'
        def append(*events):
            with self.path.open('a') as stream:
                for event in events:
                    stream.write(json.dumps(event) + '\n')

        def delivered(text, kind='human', mode='prompt'):
            return dict(type='attachment', attachment=dict(type='queued_command', prompt=text,
                        origin=dict(kind=kind), commandMode=mode))

        append(dict(type='user', message=dict(content='[colony] Mail arrived.')),
               dict(type='queue-operation', operation='enqueue', content='Only queued.'),
               delivered('A job ended.', 'task-notification', 'task-notification'),
               delivered('Output from another agent.', 'agent'),
               delivered('echo hello', mode='bash'))
        self.assertEqual(context.tail(context.transcript(self.s)), [])
        append(delivered('<pasted_content id="abc">\nKeep  both copies.\n</pasted_content>'))
        self.assertRaisesRegex(ValueError, 'personal exchange', context.tail, context.transcript(self.s))
        context._cache.clear()
        append(delivered('[colony] Another notice.'),
               dict(type='assistant', message=dict(content='Both saved.', stop_reason='end_turn')))
        self.assertEqual(context.tail(context.transcript(self.s)), [
            dict(role='user', text='Keep  both copies.'), dict(role='assistant', text='Both saved.')])

    def test_claude_task_notification_is_not_an_unanswered_personal_message(self):
        self.s['provider'] = 'claude'
        def append(*events):
            with self.path.open('a') as stream:
                for event in events:
                    stream.write(json.dumps(event) + '\n')
        notice = '<task-notification>Stopped.</task-notification>'
        task = dict(type='user', origin=dict(kind='task-notification'), promptSource='system',
                    queueTranscriptOnly=True, message=dict(content=notice))
        answer = dict(type='assistant', message=dict(content='Done.', stop_reason='end_turn'))
        append(dict(type='user', message=dict(content='Check the result.')), answer)
        expected = context.tail(context.transcript(self.s))
        append(task, dict(type='user', message=dict(content='[colony] An update.')), answer)
        context._cache.clear()
        self.assertEqual(context.tail(context.transcript(self.s)), expected)
        paste = '<pasted_content id="a1">\n[colony] Context carry-over (1234567890abcdef).\n</pasted_content>'
        append(dict(type='user', message=dict(content=paste)), answer)
        self.assertEqual(context.tail(context.transcript(self.s)), expected)
        # Identical text copied by the person must still hold the move until answered.
        append(dict(type='user', origin=dict(kind='human'), message=dict(content=notice)), task)
        self.assertRaisesRegex(ValueError, 'personal exchange', context.tail, context.transcript(self.s))

    def test_claude_native_command_records_do_not_leave_an_unanswered_exchange(self):
        self.claude(130_000)
        expected = context.tail(context.transcript(self.s))
        native = '<command-message>compact</command-message>\n<command-name>/compact</command-name>\n<command-args></command-args>'
        with self.path.open('a') as stream:
            stream.write(json.dumps(dict(type='user', message=dict(content='/compact'))) + '\n')
        self.assertRaisesRegex(ValueError, 'personal exchange', context.tail, context.transcript(self.s))
        with self.path.open('a') as stream:
            for event in (dict(type='user', message=dict(content=native)), dict(type='system', subtype='compact_boundary'),
                          dict(type='user', message=dict(content='<local-command-stdout>Compacted</local-command-stdout>')),
                          dict(type='user', message=dict(content='[colony] Maintenance notice.')),
                          dict(type='assistant', message=dict(content='Received.', stop_reason='end_turn'))):
                stream.write(json.dumps(event) + '\n')
        snapshot = context.transcript(self.s)
        self.assertEqual(context.tail(snapshot), expected)
        self.assertGreater(snapshot['version'], 3)
        with self.path.open('a') as stream:
            stream.write(json.dumps(dict(type='user', message=dict(content='/compact is the command I need help with.'))) + '\n')
        self.assertRaisesRegex(ValueError, 'personal exchange', context.tail, context.transcript(self.s))

    def test_claude_summary_carry_is_not_reinjected_but_verbatim_tail_survives(self):
        self.s['provider'] = 'claude'
        atomic_json(context.file(self.root, 'context-session.json'), self.s)
        self.state('prepared', tail=[dict(role='user', text='Keep the exact recent words.')], boundary=0,
                   discussion='rollout.0')
        carry = '<colony-carry id="1234567890abcdef">Already sent the invoice; do not repeat.</colony-carry>'
        events = [dict(type='assistant', message=dict(content=carry)),
                  dict(type='system', subtype='compact_boundary'),
                  dict(type='user', isCompactSummary=True, message=dict(content='Native summary: ' + carry))]
        self.path.write_text(''.join(json.dumps(e) + '\n' for e in events))
        payload = dict(self.payload, hook_event_name='SessionStart', source='compact')
        with patch.object(context, 'register', return_value=True):
            restored = context.on_prompt(self.root, 'claude', payload)
        self.assertNotIn('Already sent the invoice', restored)
        self.assertIn('Keep the exact recent words.', restored)
        self.assertIn('native summary already retains', restored)
        self.assertIn('Their discussion: colony history rollout.0', restored)
        context._cache.clear()
        self.assertIn('Already sent the invoice', context.transcript(self.s)['summary'])

    def test_claude_compaction_keeping_the_carry_reply_word_for_word_does_not_repeat_it(self):
        self.s['provider'] = 'claude'
        atomic_json(context.file(self.root, 'context-session.json'), self.s)
        self.state('prepared', tail=[], boundary=0)
        carry = '<colony-carry id="1234567890abcdef">Already sent the invoice; do not repeat.</colony-carry>'
        events = [dict(type='assistant', uuid='u-old', message=dict(content='<colony-carry id="fedcba0987654321">Older.</colony-carry>')),
                  dict(type='assistant', uuid='u-carry', message=dict(content=[dict(type='text', text=carry)])),
                  dict(type='system', subtype='compact_boundary',
                       compactMetadata=dict(preservedMessages=dict(uuids=['u-carry'], allUuids=['u-x', 'u-carry']))),
                  dict(type='user', isCompactSummary=True, message=dict(content='Native summary, the carry reworded.'))]
        self.path.write_text(''.join(json.dumps(e) + '\n' for e in events))
        with patch.object(context, 'register', return_value=True):
            restored = context.on_prompt(self.root, 'claude', dict(self.payload, hook_event_name='SessionStart', source='compact'))
        self.assertNotIn('Already sent the invoice', restored)
        self.assertIn('kept word for word', restored)
        context._cache.clear()
        self.assertEqual(context.transcript(self.s)['preserved'], ['1234567890abcdef'], 'only the one kept, read back from the cache')

    def test_claude_summary_quoting_only_colonys_request_still_restores_the_carry(self):
        self.s['provider'] = 'claude'
        atomic_json(context.file(self.root, 'context-session.json'), self.s)
        self.state('prepared', tail=[], boundary=0)
        request = '[colony] Context carry-over (1234567890abcdef). Reply only inside <colony-carry id="1234567890abcdef">...</colony-carry>.'
        events = [dict(type='system', subtype='compact_boundary'),
                  dict(type='user', isCompactSummary=True, message=dict(content='All user messages: ' + request))]
        self.path.write_text(''.join(json.dumps(e) + '\n' for e in events))
        with patch.object(context, 'register', return_value=True):
            restored = context.on_prompt(self.root, 'claude', dict(self.payload, hook_event_name='SessionStart', source='compact'))
        self.assertIn('Already sent the invoice; do not repeat.', restored)

    def test_codex_compaction_keeping_colonys_request_verbatim_still_restores_the_carry(self):
        request = '[colony] Context carry-over (1234567890abcdef). Reply only inside <colony-carry id="1234567890abcdef">...</colony-carry>.'
        self.message('user', 'Keep blue.'); self.message('assistant', 'Already sent.')
        self.message('user', request)
        self.message('assistant', '<colony-carry id="1234567890abcdef">Already sent the invoice; do not repeat.</colony-carry>')
        self.state()
        context.before_compact(self.root, 'codex', self.payload)
        kept = [dict(type='message', role='user', content=[dict(type='input_text', text=t)]) for t in ('Keep blue.', request)]
        self.event('compacted', dict(message='', replacement_history=kept + [dict(type='compaction', encrypted_content='opaque')]))
        prompt = dict(self.payload, hook_event_name='UserPromptSubmit')
        text = context.on_prompt(self.root, 'codex', prompt)
        self.assertIn('Already sent the invoice; do not repeat.', text)
        self.assertNotIn('already retains', text)
        self.event('compacted', dict(message='Summary: Already sent the\ninvoice;  do not repeat.'))
        self.assertIn('already retains', context.on_prompt(self.root, 'codex', prompt), 'the summary itself holds it')

    def test_original_carry_before_compaction_is_not_mistaken_for_summary(self):
        self.message('user', 'Original words')
        self.message('assistant', '<colony-carry id="1234567890abcdef">Original carry.</colony-carry>')
        self.event('compacted', dict(message='A native summary without that carry.'))
        self.assertEqual(context.transcript(self.s)['summary'], 'A native summary without that carry.')
        self.assertFalse(context.retained('Original carry.', context.transcript(self.s)['summary']))

    def test_safety_checks_busy_attached_drafts_pauses_and_pending_delivery(self):
        from colony import usage, mail
        with patch.object(console, 'running', return_value=True), patch.object(console, 'attached', return_value=False), \
                patch.object(console, 'drafting', return_value=False), patch.object(console, 'snapshot', return_value={'state': 'idle'}) as screen, \
                patch.object(usage, 'paused', return_value={}) as paused, patch.object(board, 'open_notes', return_value=[]) as notes, \
                patch.object(mail, 'read_inbox', return_value=[]):
            self.assertTrue(context.safe(self.root))
            screen.return_value = {'state': 'working'}; self.assertFalse(context.safe(self.root))
            screen.return_value = {'state': 'working', 'resting': True}
            self.assertTrue(context.safe(self.root), 'its turn over, its helpers still at work: nothing to wait for')
            screen.return_value = {'state': 'idle'}
            paused.return_value = {str(self.root): {}}; self.assertFalse(context.safe(self.root))
            paused.return_value = {}
            notes.return_value = [dict(delivered_at=None)]; self.assertFalse(context.safe(self.root))
            notes.return_value = []
            with patch.object(console, 'drafting', return_value=True): self.assertFalse(context.safe(self.root))
            with patch.object(console, 'attached', return_value=True): self.assertFalse(context.safe(self.root))

    def test_fresh_usage_releases_guard_without_waiting_for_cooldown(self):
        self.state('restored'); self.usage(50000)
        st = context.read(context.file(self.root)); st.update(await_usage=1, retry_after=time.time()+3600)
        atomic_json(context.file(self.root), st)
        with patch.object(context, 'safe', return_value=True), patch.object(console, 'type_into') as typed:
            context.tick(self.root); typed.assert_not_called()
        self.assertNotIn('await_usage', context.read(context.file(self.root)))
        self.assertEqual(board.read(self.root, 'context-history.jsonl')[-1]['after'], 50000)

    def test_ineffective_refresh_does_not_loop(self):
        self.state('restored'); self.usage(150000)
        st = context.read(context.file(self.root)); st.update(await_usage=1, retry_after=0)
        atomic_json(context.file(self.root), st)
        with patch.object(context, 'safe', return_value=True), patch.object(console, 'type_into') as typed:
            context.tick(self.root); context.tick(self.root); typed.assert_not_called()
        self.assertIn('ineffective', context.read(context.file(self.root)))

    def test_deliberately_new_session_does_not_inherit_old_usage_guard_or_carry(self):
        st = self.state('restored')
        st.update(await_usage=999999, ineffective='old session', carry=dict(text='old intent', at='yesterday'))
        atomic_json(context.file(self.root), st)
        atomic_json(context.file(self.root, 'context-session.json'), dict(self.s, id='new-session'))
        with patch.object(context, 'safe', return_value=True):
            context.tick(self.root)
        st = context.read(context.file(self.root))
        self.assertEqual(set(st), {'last', 'session', 'carries'})
        self.assertEqual(st['carries'], {'exact-id': dict(text='old intent', at='yesterday')}, 'the old conversation keeps its own')
        self.assertEqual(board.read(self.root, 'context-history.jsonl')[-1]['status'], 'new conversation')

    def test_a_long_last_exchange_is_restored_trimmed_within_the_hook_limit_and_the_refresh_goes_ahead(self):
        self.message('user', 'Keep the colour periwinkle. ' + 'Ω😀 and more. ' * 900)
        self.message('assistant', 'Starting. ' + 'step done; ' * 700 + 'All finished: the invoice is already sent.')
        self.usage()                                   # 125,000 of a 200,000 window: over the threshold
        carry = 'Ω' * ((context.CARRY_BUDGET + context.CARRY_SLACK) // 2)      # the largest carry-over it takes
        with patch.object(context, 'safe', return_value=True), patch.object(console, 'type_into', return_value=True) as typed:
            context.tick(self.root)
            self.assertIn('Context carry-over', typed.call_args.args[1], 'not deferred: the carry-over is asked for')
            job = context.read(context.file(self.root))['job']
            self.assertTrue(context.carry_reply(self.root, 'codex', dict(self.payload, hook_event_name='Stop',
                            last_assistant_message=f'<colony-carry id="{job["id"]}">{carry}</colony-carry>')))
            context.tick(self.root)
            self.assertEqual(typed.call_args.args[1], '/compact')
        context.before_compact(self.root, 'codex', self.payload)
        self.event('compacted', dict(message='A native summary.'))
        prompt = dict(self.payload, hook_event_name='UserPromptSubmit')
        text = context.on_prompt(self.root, 'codex', prompt)
        self.assertIn('Keep the colour periwinkle.', text, 'its start')
        self.assertIn('All finished: the invoice is already sent.', text, 'its end')
        self.assertIn('[colony trimmed this exchange to fit the restoration budget', text)
        self.assertIn(carry, text)
        self.assertIn('Their discussion: colony history rollout.0', text)
        self.assertLessEqual(len(text.encode()), context.OUTPUT_BUDGET)
        self.assertLess(len(text), 10_000, "within Claude Code's hook output limit")
        context.delivered(self.root, prompt)
        self.message('developer', text)
        context.on_prompt(self.root, 'codex', prompt)
        rows = board.read(self.root, 'context-history.jsonl')
        self.assertEqual([r['status'] for r in rows], ['restored'], 'nothing deferred on the way')
        self.assertEqual((rows[0]['trigger'], rows[0]['carry_bytes'], rows[0]['exchanges']), ('scheduled', len(carry.encode()), 1))
        self.assertGreater(rows[0]['trimmed'], 0)
        self.assertIn('restored trimmed', rows[0]['reason'])

    def test_a_conversation_left_and_taken_up_again_restores_its_own_carry_over_and_the_history_says_why(self):
        """Colony's console went to Codex and back on 22-23 October: the switch cleared the refresh state, the Claude
        conversation's carry-over with it, and the 12 native compactions after it restored none, with no reason logged."""
        self.message('user', 'Keep blue.'); self.message('assistant', 'Kept.')
        self.state('requested')
        self.assertTrue(context.carry_reply(self.root, 'codex', dict(self.payload, hook_event_name='Stop',
                        last_assistant_message='<colony-carry id="1234567890abcdef">Already sent the invoice.</colony-carry>')))
        other = self.root / 'other.jsonl'
        other.write_text(''.join(json.dumps(dict(type='response_item', payload=p)) + '\n' for p in (
            dict(type='message', role='user', content=[dict(type='input_text', text='Hello again.')]),)))
        mine, theirs = self.payload, dict(self.payload, session_id='other-id', transcript_path=str(other))
        def compact(payload, path):
            """A native compaction in that conversation, and what it restores."""
            context.before_compact(self.root, 'codex', payload)
            with path.open('a') as f:
                f.write(json.dumps(dict(type='compacted', payload=dict(message='summary'))) + '\n')
            prompt = dict(payload, hook_event_name='UserPromptSubmit')
            text = context.on_prompt(self.root, 'codex', prompt)
            context.delivered(self.root, prompt)
            with path.open('a') as f:
                f.write(json.dumps(dict(type='response_item', payload=dict(type='message', role='developer',
                        content=[dict(type='input_text', text=text)]))) + '\n')
            context.on_prompt(self.root, 'codex', prompt)
            return text
        for payload in (theirs, mine):                 # away to another conversation, and back
            self.assertTrue(context.register(self.root, 'codex', dict(payload, hook_event_name='SessionStart')))
            with patch.object(context, 'safe', return_value=False):
                context.tick(self.root)
            restored = compact(payload, other if payload is theirs else self.path)
            if payload is theirs:
                self.assertIn('(none)', restored, 'a new conversation inherits nothing')
        self.assertIn('Already sent the invoice.', restored, 'its own carry-over, back with it')
        rows = board.read(self.root, 'context-history.jsonl')
        self.assertEqual([r['status'] for r in rows], ['new conversation', 'restored', 'new conversation', 'restored'])
        self.assertEqual((rows[1]['trigger'], rows[1]['carry_bytes']), ('native', 0))
        self.assertIn('no carry-over is recorded in this conversation yet', rows[1]['reason'])
        self.assertEqual((rows[3]['trigger'], rows[3]['reason']), ('native', ''))
        self.assertTrue(rows[3]['carry_at'] and rows[3]['carry_bytes'])

    def test_a_carry_over_recorded_before_they_were_kept_apart_stays_with_its_conversation(self):
        st = self.state('restored')
        st['carry'] = dict(text='Older single carry-over.', at='earlier')
        atomic_json(context.file(self.root), st)
        self.message('user', 'blue'); self.message('assistant', 'yes')
        context.before_compact(self.root, 'codex', self.payload)
        st = context.read(context.file(self.root))
        self.assertEqual((st['job']['carry'], st['job']['written']), ('Older single carry-over.', 'earlier'))
        self.assertEqual(st['carries'], {'exact-id': dict(text='Older single carry-over.', at='earlier')})
        self.assertNotIn('carry', st)

    def test_a_carry_over_too_large_is_deferred_in_the_history_with_its_size(self):
        self.state('requested')
        over = context.CARRY_BUDGET + context.CARRY_SLACK + 1
        payload = dict(self.payload, hook_event_name='Stop',
                       last_assistant_message='<colony-carry id="1234567890abcdef">' + 'x' * over + '</colony-carry>')
        self.assertTrue(context.carry_reply(self.root, 'codex', payload))
        row = board.read(self.root, 'context-history.jsonl')[-1]
        self.assertEqual((row['status'], row['reason']), ('deferred', f'Carry-over was empty or too large ({over:,} bytes).'))

    def test_a_carry_over_a_little_over_its_budget_is_taken(self):
        self.state('requested')
        payload = dict(self.payload, hook_event_name='Stop',
                       last_assistant_message='<colony-carry id="1234567890abcdef">' + 'x' * (context.CARRY_BUDGET + 28)
                                              + '</colony-carry>')
        self.assertTrue(context.carry_reply(self.root, 'codex', payload))
        self.assertEqual(context.read(context.file(self.root))['job']['phase'], 'ready')


class WaitingTest(unittest.TestCase):
    """R137: a check before each shell command turns back waiting on a clock, for both programs; a loop inside one
    command waits on its condition in a single step and goes through."""
    TURNED_BACK = ["sleep 30", "sleep 15s", "sleep 1m", "sleep 17.5", "sleep 5 5 5", "sleep infinity", "sleep 120",
                   "sleep 60 && tail -5 out.log", "sleep 45; grep -c ERROR out.log", "sleep 45 && grep -q ok log",
                   "(sleep 20; ls)", "x=$(sleep 16; date)", "cd x &&\nsleep 20\ncat log",
                   "for f in *.log; do echo $f; done; sleep 30; ls",
                   "while true; do for i in 1 2; do ls; done; done; sleep 60"]
    LET_THROUGH = ["sleep 3; curl -s http://127.0.0.1:8790/healthz", "sleep 2; pgrep -af colony", "sleep 2; curl -s x",
                   "cd x && sleep 4.9", "for f in *.log; do echo $f; done; sleep 2", "echo sleep 30",
                   "sleep 5; curl -s x", "(sleep 10; ls)", "x=$(sleep 6; date)", "cd x && sleep 14.9",   # settling, Dec 9
                   "grep -n 'sleep 30' f", "sleep 30 &", "sleep $N", "python3 -c 'import time; time.sleep(30)'",
                   "cat > f <<EOF\nsleep 30\nEOF\nls", "git status", "",
                   "while ! test -f x; do sleep 10; done",
                   "timeout 400 bash -c 'until curl -sf localhost:8790/healthz; do sleep 3; done'",
                   "for i in 1 2 3; do curl -s localhost:8790/healthz; sleep 1; done",
                   "until curl -s x; do sleep 30; done; tail -5 out.log",
                   "while true; do for i in 1 2; do ls; done; sleep 60; done"]

    def payload(self, program, command, **extra):
        tool = "Bash" if program == "claude" else "exec_command"
        return {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_use_id": "t1", "session_id": "s",
                "tool_input": dict(command=command, **extra)}

    def run_hook(self, program, raw):
        import io
        from colony import waiting
        out = io.StringIO()
        self.assertEqual(waiting.hook(program, io.StringIO(raw), out), 0)
        return out.getvalue().strip()

    def test_each_program_turns_back_sleep_and_check_and_lets_the_rest_through(self):
        from colony import providers
        for program in ("claude", "codex"):
            p = providers.get(program)
            for command in self.TURNED_BACK:
                with self.subTest(program=program, command=command):
                    said = json.loads(self.run_hook(program, json.dumps(self.payload(program, command))))
                    out = said["hookSpecificOutput"]
                    self.assertEqual((out["hookEventName"], out["permissionDecision"]), ("PreToolUse", "deny"))
                    self.assertEqual(out["permissionDecisionReason"], p.WAIT_FREE)
            for command in self.LET_THROUGH:
                with self.subTest(program=program, command=command):
                    said = self.run_hook(program, json.dumps(self.payload(program, command)))
                    self.assertEqual(said, "{}" if program == "codex" else "")
        self.assertIn("background", providers.get("claude").WAIT_FREE)
        self.assertIn("until <check>", providers.get("claude").WAIT_FREE)
        self.assertIn("wait_agent", providers.get("codex").WAIT_FREE)
        self.assertIn("long sleep", providers.get("codex").WAIT_FREE)
        # Codex reports its shell as Bash too, and may send its arguments as a JSON string
        codex = dict(self.payload("codex", "sleep 30"), tool_name="Bash")
        self.assertIn("deny", self.run_hook("codex", json.dumps(codex)))
        codex["tool_input"] = json.dumps({"command": "sleep 30"})
        self.assertIn("deny", self.run_hook("codex", json.dumps(codex)))

    def test_already_in_the_background_goes_through(self):
        said = self.run_hook("claude", json.dumps(self.payload("claude", "sleep 60 && tail out.log", run_in_background=True)))
        self.assertEqual(said, "")

    def test_helper_cleanup_is_scoped_to_its_children(self):
        from colony import waiting
        for program, allowed in (("claude", ""), ("codex", "{}")):
            def decision(cmd, **fields):
                return self.run_hook(program, json.dumps(dict(self.payload(program, cmd, run_in_background=True), **fields)))
            with patch.dict(os.environ, COLONY_HAND="h-example"):
                for command in ("pkill -f 'python worker'", "cd trial && /usr/bin/pkill -9f worker",
                                "true\nkillall server", "pkill --help; killall -TERM server",
                                "bash -lc 'pkill -f worker || true'", "if true; then pkill worker; fi"):
                    with self.subTest(program=program, command=command):
                        out = json.loads(decision(command))["hookSpecificOutput"]
                        self.assertEqual(out["permissionDecision"], "deny")
                        self.assertEqual(out["permissionDecisionReason"], waiting.CLEANUP)
                for command in ('kill "$child"', 'pgrep -af worker', 'echo "pkill -f worker"',
                                "cat <<'END'\nkillall worker\nEND", "pkill --help", "pkill -0 worker"):
                    self.assertEqual(decision(command), allowed)
            with patch.dict(os.environ, COLONY_HAND=""):
                self.assertEqual(decision("pkill -f worker"), allowed)
                for helper in (dict(agent_id="a"), dict(subagent=True), dict(transcript_path="/x/subagents/y")):
                    self.assertIn("deny", decision("pkill -f worker", **helper))

    def test_any_doubt_lets_the_command_through(self):
        for program, allowed in (("claude", ""), ("codex", "{}")):
            for raw in ("", "not json", "[1, 2]", "null", json.dumps({"tool_name": "Bash"}),
                        json.dumps({"tool_name": "Bash", "tool_input": "{broken"}),
                        json.dumps({"tool_name": "Bash", "tool_input": {"command": 30}}),
                        json.dumps({"tool_name": "Read", "tool_input": {"command": "sleep 30"}}),
                        json.dumps({"tool_name": "Monitor", "tool_input": {"command": "sleep 30"}})):
                with self.subTest(program=program, raw=raw):
                    self.assertEqual(self.run_hook(program, raw), allowed)
        self.assertEqual(self.run_hook("someone", json.dumps(self.payload("claude", "sleep 30"))), "")
        self.assertEqual(self.run_hook(None, json.dumps(self.payload("claude", "sleep 30"))), "")

    def test_a_commit_chained_to_a_piped_test_run_is_turned_back(self):
        # R157: the pipe reports its reader's status, so the commit follows `tail`, not the tests
        from colony import waiting
        msg = "git commit -qm 'a change'"
        turned_back = [
            f"python3 tests/run.py 2>&1 | tail -3 && {msg}",                 # the case the first count missed
            f"python3 -m unittest tests.test_board | tail -5 && git add -A && {msg}",
            f"python -m pytest -q 2>&1 | tail -2; git add src && {msg}",
            f"cd app && npm test 2>&1 | grep -E 'pass|fail'\ngit add -A\n{msg}",
            f"pytest -q |& tee out.log && {msg}",
            f"if cargo test 2>&1 | tail -1; then {msg}; fi",
            f"go test ./... | head -20 || exit 1; git -C /repo commit -qm x",
            "pytest -q 2>&1 | tail -3 && git commit -qm x -F - <<'EOF'\nthe message\nEOF",
            f"out=$(pytest -q 2>&1 | tail -3); echo \"$out\"; {msg}"]
        let_through = [
            f"python3 tests/run.py && {msg}",
            f"python3 tests/run.py > out.txt 2>&1 && {msg}",
            f"set -o pipefail; python3 tests/run.py 2>&1 | tail -3 && {msg}",
            f"pytest -q | tail -3; test ${{PIPESTATUS[0]}} -eq 0 && {msg}",
            f"pytest --co -q 2>&1 | tail -2; {msg}",
            f"pytest --collect-only -q | tail -1 && {msg}",
            "python3 tests/run.py 2>&1 | tail -3",
            f"pytest -q tests && git status --short | grep -c M; {msg}",
            f"git status | tail -3 && {msg}",
            f"pytest -q || echo failed; {msg}",
            "cat > notes.md <<'EOF'\npytest | tail -3 && git commit -m x\nEOF\nls",
            "pytest -q 2>&1 | tail -3 && git log --oneline | grep commit"]
        for command in turned_back:
            with self.subTest(command=command):
                self.assertTrue(waiting.commits_unread(command))
        for command in let_through:
            with self.subTest(command=command):
                self.assertFalse(waiting.commits_unread(command))
        for program, allowed in (("claude", ""), ("codex", "{}")):
            said = json.loads(self.run_hook(program, json.dumps(self.payload(program, turned_back[0]))))
            self.assertEqual(said["hookSpecificOutput"]["permissionDecision"], "deny")
            self.assertEqual(said["hookSpecificOutput"]["permissionDecisionReason"], waiting.UNREAD)
            self.assertEqual(self.run_hook(program, json.dumps(self.payload(program, let_through[1]))), allowed)
        # in the background it commits over the failure just the same; and the refusal says the free way
        said = self.run_hook("claude", json.dumps(self.payload("claude", turned_back[0], run_in_background=True)))
        self.assertIn("deny", said)
        self.assertIn("on their own exit status", waiting.UNREAD)
        self.assertIn("set -o pipefail", waiting.UNREAD)

    def test_the_installed_command_answers_through_the_cli(self):
        import subprocess, sys
        from colony import providers
        for program in ("claude", "codex"):
            matcher, command = next(e for e in providers.get(program).tool_hooks["PreToolUse"] if e[0] == "Bash")
            args = [sys.executable, "-m", "colony"] + command.split()[1:]
            ran = subprocess.run(args, input=json.dumps(self.payload(program, "sleep 60 && tail -5 out.log")),
                                 capture_output=True, text=True, cwd=Path(__file__).parent.parent, timeout=30)
            self.assertEqual(ran.returncode, 0, ran.stderr)
            self.assertEqual(json.loads(ran.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")
            ran = subprocess.run(args, input="garbage", capture_output=True, text=True,
                                 cwd=Path(__file__).parent.parent, timeout=30)
            self.assertEqual((ran.returncode, ran.stdout.strip()), (0, "{}" if program == "codex" else ""))

    def test_claude_settings_get_the_hook_and_lose_it_with_colonys_others(self):
        from colony import providers
        claude = providers.get("claude")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            settings = root / ".claude" / "settings.json"
            settings.parent.mkdir()
            mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}
            settings.write_text(json.dumps({"hooks": {"PreToolUse": [mine]}}))
            claude.wire(root, "")
            claude.wire(root, "")                            # again: nothing added twice
            entries = json.loads(settings.read_text())["hooks"]["PreToolUse"]
            ours = {"matcher": "Bash", "hooks": [{"type": "command", "command": "colony context --hook wait --console claude"}]}
            hand = {"matcher": "Agent|Task", "hooks": [{"type": "command", "command": "colony hand --hook"}]}
            resume = {"matcher": "SendMessage", "hooks": [{"type": "command", "command": "colony context --hook resume --console claude"}]}
            self.assertEqual(entries, [mine, ours, hand, resume])
            claude._unhook(settings)
            self.assertEqual(json.loads(settings.read_text())["hooks"], {"PreToolUse": [mine]})

    def test_codex_gets_the_hook_at_launch_and_in_app_access(self):
        import shlex, tomllib
        from colony import codex_remote, bench, providers
        codex = providers.get("codex")
        ours = {"matcher": "Bash", "hooks": [{"type": "command", "command": "colony context --hook wait --console codex"}]}
        self.assertIn(ours, providers.hook_entries(codex)["PreToolUse"])
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, COLONY_BOARD_HOME=folder), \
                patch.object(bench, "effective", return_value={}):
            root = Path(folder) / "project"
            root.mkdir()
            board.save_registry({"roots": [], "settings": {"messaging": False}})
            args = shlex.split(codex.command("plants", {}))
            hooks = {}
            for i, arg in enumerate(args[:-1]):
                if arg == "-c" and args[i + 1].startswith("hooks."):
                    hooks.update(tomllib.loads(args[i + 1])["hooks"])
            self.assertIn(ours, hooks["PreToolUse"])
            config = codex_remote.overrides(root, codex_remote.home_for(root), {"permissions": "ask"})
            pre = config["hooks.PreToolUse"]
            self.assertIn(ours, pre)
            self.assertTrue(any(e.get("matcher") == ".*request_user_input.*" for e in pre),
                            "the question hook stays beside it")


class HelperCompactionTest(unittest.TestCase):
    """R205: a helper's compaction waits for a clean moment past its size; a large finished helper isn't resumed."""

    def setUp(self):
        from colony import compaction
        self.c = compaction
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.parent = self.dir / "s1.jsonl"
        self.parent.write_text("")
        (self.dir / "s1" / "subagents").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def helper(self, steps, agent="a1", finished=None):
        """A helper transcript: steps are (tokens, tool name, input, result, is_error), or ("lead", text)."""
        lines, n = [{"type": "user", "message": {"content": "Build it."}}], 0
        for s in steps:
            if s[0] == "lead":
                lines.append({"type": "user", "message": {"content": s[1]}})
                continue
            n += 1
            tokens, name, inp, result, error = s
            lines.append({"type": "assistant", "message": {"id": f"m{n}", "usage": {"input_tokens": 2, "cache_read_input_tokens": tokens},
                          "content": [{"type": "tool_use", "id": f"t{n}", "name": name, "input": inp}]}})
            lines.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{n}",
                          "content": result, "is_error": error}]}})
        path = self.dir / "s1" / "subagents" / f"agent-{agent}.jsonl"
        path.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
        if finished is not None:
            path.with_name(f"agent-{agent}.meta.json").write_text(json.dumps({"agentType": "colony-routine", "finished": finished}))
        return path

    def ask(self, steps):
        self.helper(steps)
        return self.c.moment_hook({"transcript_path": str(self.parent), "agent_id": "a1", "agent_type": "colony-routine",
                                   "trigger": "auto"}, home=self.dir)

    def test_a_compaction_waits_below_its_size_and_mid_step_and_goes_ahead_past_the_ceiling(self):
        code, out, err = self.ask([(200_000, "Bash", {"command": "git commit -m x"}, "[b 1a2b] x", False)])
        self.assertEqual(2, code)
        self.assertIn("clean moment", err)
        self.assertEqual(2, self.ask([(400_000, "Read", {"file_path": "/x/a.py"}, "code", False)])[0])
        self.assertEqual(2, self.ask([(400_000, "Bash", {"command": "pytest tests"}, "3 passed, 1 failed", False)])[0])
        code, out, err = self.ask([(800_000, "Read", {"file_path": "/x/a.py"}, "code", False)])
        self.assertEqual(0, code)
        self.assertIn("word for word", out)
        logged = [json.loads(x) for x in (self.dir / "compactions.jsonl").read_text().splitlines()]
        self.assertEqual([False, False, False, True], [x["go"] for x in logged])

    def test_it_goes_ahead_at_a_commit_a_passing_run_a_notes_write_or_a_new_round(self):
        self.assertEqual(0, self.ask([(400_000, "Bash", {"command": "git -C /w commit -m x"}, "[b 1a2b] x\n 2 files changed", False)])[0])
        self.assertEqual(0, self.ask([(400_000, "Bash", {"command": "python3 -m unittest tests.test_a"}, "Ran 4 tests\n\nOK", False)])[0])
        self.assertEqual(0, self.ask([(400_000, "Write", {"file_path": "/tmp/s/r130-notes.md"}, "File created", False)])[0])
        self.assertEqual(0, self.ask([(400_000, "Read", {"file_path": "/x/a.py"}, "code", False),
                                      ("lead", "A review found two faults: fix them.")])[0])
        self.assertEqual(2, self.ask([(400_000, "Bash", {"command": "git commit -m x"}, "nothing to commit, working tree clean", False)])[0])
        out = self.ask([(400_000, "Bash", {"command": "git commit -m x"}, "[b 1a2b] x", False)])[1]
        self.assertIn(str(self.dir / "s1" / "subagents" / "agent-a1.jsonl"), out)

    def test_a_helper_message_starting_the_next_step_ends_the_clean_moment_after_a_commit(self):
        path = self.helper([(400_000, "Bash", {"command": "git commit -m x"}, "[b 1a2b] x", False)])
        entries = self.c._entries(path)
        self.assertEqual(self.c.decide(entries)[:2], (True, "just committed"))
        entries.append({"type": "assistant", "message": {
            "content": [{"type": "text", "text": "I'll start the migration by mapping the old schema."}],
        }})
        self.assertEqual(self.c.decide(entries)[:2], (False, "mid-step"))

    def test_a_large_finished_helper_is_not_resumed_and_a_running_or_small_one_is(self):
        def send(to="a1"):
            return self.c.resume_guard({"tool_name": "SendMessage", "transcript_path": str(self.parent),
                                        "tool_input": {"to": to, "message": "Fix the two findings."}}, home=self.dir)
        self.helper([(600_000, "Bash", {"command": "ls"}, "x", False)], finished=True)
        why = send()
        self.assertIn("600k", why)
        self.assertIn("fresh", why)
        self.helper([(600_000, "Bash", {"command": "ls"}, "x", False)], finished=False)
        self.assertIsNone(send())
        self.helper([(120_000, "Bash", {"command": "ls"}, "x", False)], finished=True)
        self.assertIsNone(send())
        self.assertIsNone(send("nobody"))

    def test_sent_again_soon_after_it_was_turned_back_a_large_finished_helper_is_resumed_once(self):
        def send(to="a1"):
            return self.c.resume_guard({"tool_name": "SendMessage", "transcript_path": str(self.parent),
                                        "tool_input": {"to": to, "message": "Nine questions about your session."}}, home=self.dir)
        self.helper([(300_000, "Bash", {"command": "ls"}, "x", False)], finished=True)
        why = send()
        self.assertIn("send it again", why)
        self.assertIsNone(send(), "the lead chose it, with the cost named")
        self.assertIsNotNone(send(), "the next round after that is turned back again")
        self.helper([(300_000, "Bash", {"command": "ls"}, "x", False)], agent="a2", finished=True)
        self.assertIsNotNone(send("a2"), "another helper's turn-back lets nothing through")
        with open(self.dir / "compactions.jsonl", "a") as f:     # a turn-back from long ago
            f.write(json.dumps({"kind": "resume", "agent": "a3", "go": False, "at": time.time() - self.c.AGAIN - 60}) + "\n")
        self.helper([(300_000, "Bash", {"command": "ls"}, "x", False)], agent="a3", finished=True)
        self.assertIsNotNone(send("a3"))
        logged = [json.loads(x) for x in (self.dir / "compactions.jsonl").read_text().splitlines() if '"a1"' in x]
        self.assertEqual([False, True, False], [x["go"] for x in logged])

    def test_tier_helpers_carry_the_compaction_size_and_the_notes_and_waiting_lines(self):
        from colony import providers
        root = self.dir / "p"
        root.mkdir()
        providers.get("claude").write_helpers(root, {"routine": {"model": "claude-opus-5-5", "effort": "high"}})
        text = (root / ".claude" / "agents" / "colony-routine.md").read_text()
        self.assertIn(f"autoCompactWindow: {self.c.WINDOW}\n", text)
        self.assertIn("notes file", text)
        self.assertIn("one command that blocks", text)
        self.assertIn(("SendMessage", "colony context --hook resume --console claude"),
                      providers.get("claude").tool_hooks["PreToolUse"])


class RunningNotesTest(unittest.TestCase):
    """R206: helpers on a roadmap item share its running notes; colony starts them and names them to each."""

    def setUp(self):
        import io, subprocess
        from colony import hand, pool, providers, selection, worknotes
        self.io, self.hand, self.pool, self.providers, self.w = io, hand, pool, providers, worknotes
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, COLONY_BOARD_HOME=self.tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.root = Path(self.tmp.name) / "proj"
        (self.root / ".board").mkdir(parents=True)
        (self.root / "ROADMAP.md").write_text("# P\n\n## M1 — First\n\n- [~] R7 The export — people ask for it\n"
                                              "- [ ] R2 Something else\n")
        subprocess.run(["git", "-C", str(self.root), "init", "-q"], check=True)
        self.choice = {"program": "claude", "model": "claude-opus-5-5", "effort": "high", "why": "its own program"}
        for target, name, value in ((board, "root_of", lambda path=".": self.root),
                                    (providers, "of", lambda root: providers.PROVIDERS["claude"]),
                                    (pool, "choose", lambda root, tier, now=None: self.choice),
                                    (selection, "helper", lambda root, tier: {})):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def start(self, tier="colony-routine", description="Build the export", prompt="Build R7: the CSV export."):
        out = self.io.StringIO()
        self.hand.hook(self.io.StringIO(json.dumps({"tool_name": "Agent", "cwd": str(self.root), "tool_use_id": "t1",
                       "tool_input": {"subagent_type": tier, "description": description, "prompt": prompt}})), out)
        return out.getvalue()

    def test_a_tier_helper_on_an_item_starts_with_its_notes_named_and_the_file_begun(self):
        said = json.loads(self.start())["hookSpecificOutput"]
        notes = self.root / ".board" / "worknotes" / "R7.md"
        self.assertNotIn("permissionDecision", said, "the start is otherwise as the agent made it")
        self.assertEqual(said["updatedInput"]["subagent_type"], "colony-routine")
        brief = said["updatedInput"]["prompt"]
        self.assertTrue(brief.startswith("Build R7: the CSV export.\n\nRunning notes for R7"), brief)
        self.assertIn(str(notes), brief)
        text = notes.read_text()
        self.assertTrue(text.startswith("# Running notes: R7, The export\n"), text)
        self.assertIn("reading it costs less than not knowing it", text)
        self.assertIn("## Where it stands", text)
        self.assertIn("/.board/worknotes/", (self.root / ".git" / "info" / "exclude").read_text(),
                      "kept out of commits even where a project commits its .board/")
        notes.write_text(text + "\n### Nov 28, build\n- the export's dates are UTC\n")
        again = json.loads(self.start(prompt=brief))["hookSpecificOutput"]["updatedInput"]["prompt"]
        self.assertEqual(again.count(str(notes)), 1, "named once")
        self.assertIn("dates are UTC", notes.read_text(), "a file already begun is left as it is")
        starts = [json.loads(x) for x in (self.root / ".board" / "job-starts.jsonl").read_text().splitlines()]
        self.assertEqual(starts[-1]["notes"], "R7")

    def test_codex_task_name_starts_the_items_notes_and_records_the_assignment(self):
        self.choice = dict(program="codex", model="gpt-6.2-sol", effort="medium", why="its own program")
        payload = {"tool_name": "collaborationspawn_agent", "cwd": str(self.root), "tool_use_id": "t2",
                   "tool_input": {"agent_type": "colony-routine", "task_name": "r7_export_review"}}
        out = self.io.StringIO()
        self.hand.hook(self.io.StringIO(json.dumps(payload)), out, console="codex")
        self.assertEqual(json.loads(out.getvalue()), {})
        self.assertTrue(self.w.path(self.root, "R7").is_file())
        [start] = board.read(self.root, "job-starts.jsonl")
        self.assertEqual(start["notes"], "R7")

    def test_a_brief_naming_only_finished_items_gets_no_notes(self):
        # Dec 6: an audit of other projects' records named their R-numbers; colony started notes for this project's
        # finished items by the same numbers, and a helper wrote another project's findings into one
        (self.root / "ROADMAP.md").write_text((self.root / "ROADMAP.md").read_text() + "- [x] R5 An old thing\n")
        self.assertEqual(self.start(description="Audit Tide Chart's lost time",
                                    prompt="Tide Chart's R5 took 13 days; explain R5 and its sends-back."), "")
        self.assertFalse(self.w.path(self.root, "R5").exists())
        said = json.loads(self.start(description="Audit", prompt="R5 then R7: build R7's export."))["hookSpecificOutput"]
        self.assertIn("Running notes for R7", said["updatedInput"]["prompt"], "the open item it names, past a finished one")

    def test_rote_helpers_and_starts_naming_no_item_are_left_alone(self):
        self.assertEqual(self.start(tier="colony-rote"), "")
        self.assertEqual(self.start(prompt="Tidy the README."), "")
        self.assertEqual(self.start(tier="Explore"), "")
        self.assertFalse((self.root / ".board" / "worknotes" / "R2.md").exists())

    def test_a_brief_colony_hands_to_another_program_carries_the_line(self):
        import subprocess
        from unittest.mock import MagicMock
        self.choice = dict(program="codex", model="gpt-6.2-sol", effort="medium", why="cheaper")
        real = subprocess.Popen
        only_git = lambda cmd, *a, **kw: real(cmd, *a, **kw) if cmd[0] == "git" else MagicMock()   # the run: not started
        with patch.object(self.hand, "caught", lambda provider, root=None: True), \
                patch.object(self.hand, "_explicit_home", lambda root, tier, now=None, use=True: False), \
                patch("subprocess.Popen", only_git):
            said = json.loads(self.start())["hookSpecificOutput"]
        self.assertEqual(said["permissionDecision"], "deny")
        job = json.loads(next(self.hand.folder(self.root).glob("*.json")).read_text())
        self.assertIn(str(self.root / ".board" / "worknotes" / "R7.md"), job["prompt"])

    def test_a_blind_start_names_its_item_for_the_record_and_gets_no_notes(self):
        # Dec 17, a project's report: a blind reader started from an empty folder, its task name carrying the item's
        # number for the job's record, was sent to the item's notes; --blind keeps the record and leaves the notes out
        import subprocess
        from unittest.mock import MagicMock
        self.choice = dict(program="codex", model="gpt-6.2-sol", effort="medium", why="cheaper")
        real = subprocess.Popen
        only_git = lambda cmd, *a, **kw: real(cmd, *a, **kw) if cmd[0] == "git" else MagicMock()
        brief = "Read the two answers below and say which is right.\n"
        empty = Path(self.tmp.name) / "empty"
        empty.mkdir()
        with patch.object(self.hand, "caught", lambda provider, root=None: True), \
                patch.object(self.hand, "_explicit_home", lambda root, tier, now=None, use=False: False), \
                patch("subprocess.Popen", only_git):
            for blind in (False, True):
                said, started = self.hand.begin(self.root, "routine", brief, str(empty), description="r7_read",
                                                blind=blind)
                self.assertTrue(started, said)
        sent = {json.loads(p.read_text())["prompt"] for p in self.hand.folder(self.root).glob("*.json")}
        self.assertEqual(len(sent), 2)
        self.assertIn(brief, sent, "blind: the brief word for word")
        [other] = sent - {brief}
        self.assertIn("worknotes/R7.md", other, "without it, the task name's item still brings its notes")
        jobs = [json.loads(p.read_text()) for p in self.hand.folder(self.root).glob("*.json")]
        self.assertEqual({j["description"] for j in jobs}, {"r7_read"}, "both keep the item for the record")

    def test_tier_helpers_are_told_the_folder_and_a_notes_write_is_a_clean_moment(self):
        from colony import compaction
        tiers = {t: {"model": "m", "effort": "high"} for t in ("routine", "rote")}
        self.providers.get("claude").write_helpers(self.root, tiers)
        self.providers.get("codex").write_helpers(self.root, tiers)
        folder = str(self.w.folder(self.root.resolve()))
        self.assertIn(folder + "/R#.md", (self.root / ".claude" / "agents" / "colony-routine.md").read_text())
        self.assertIn(folder + "/R#.md", (self.root / ".codex" / "agents" / "colony-routine.toml").read_text())
        self.assertNotIn("worknotes", (self.root / ".claude" / "agents" / "colony-rote.md").read_text())
        entries = [{"type": "assistant", "message": {"usage": {"input_tokens": 400_000}, "content": [
                       {"type": "tool_use", "id": "t1", "name": "Edit", "input": {"file_path": folder + "/R7.md"}}]}},
                   {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}}]
        self.assertEqual(compaction.decide(entries)[:2], (True, "just wrote its notes"))

    def test_an_item_done_with_notes_kept_tells_its_lead_once_to_look_them_over(self):
        road = self.root / "ROADMAP.md"
        notes = lambda: [json.loads(x) for x in (self.root / ".board" / "notes.jsonl").read_text().splitlines()] \
            if (self.root / ".board" / "notes.jsonl").exists() else []
        self.w.check(self.root)
        self.assertFalse(self.w.folder(self.root).exists(), "no notes yet: nothing to look at")
        self.w.ensure(self.root, "R2")
        p = self.w.ensure(self.root, "R7")
        self.w.check(self.root)                                     # first look: what was done before isn't news
        p.write_text(p.read_text() + "\n### Nov 28, build\n- the export's dates are UTC\n")
        road.write_text(road.read_text().replace("[~] R7", "[x] R7").replace("[ ] R2", "[x] R2"))
        self.w.check(self.root)
        said = notes()
        self.assertEqual([n["anchor"] for n in said], [{"item": "R7"}], "R2's notes hold only their head")
        self.assertTrue(said[0]["quiet"])
        self.assertIn(str(p), said[0]["text"])
        self.assertIn("most of them end with it", said[0]["text"])
        self.assertIn("(" + str(p) + ", 2 lines)", said[0]["text"])
        road.write_text(road.read_text().replace("[x] R7", "[~] R7"))
        self.w.check(self.root)
        road.write_text(road.read_text().replace("[~] R7", "[x] R7"))
        self.w.check(self.root)
        self.assertEqual(len(notes()), 1, "once per item")
