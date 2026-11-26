"""Same-chat refresh boundaries and recovery, with isolated provider transcripts."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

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

    def assert_refresh_waits(self):
        from colony import continuation
        with patch.object(context, 'safe', return_value=True), patch.object(continuation, 'hold') as held, \
                patch.object(console, 'type_into') as typed:
            context.tick(self.root)
        held.assert_not_called()
        typed.assert_not_called()
        self.assertFalse(context.refreshing(self.root), 'unfinished work must not acquire a refresh hold')

    def usage(self, tokens=125_000, total=900_000):
        self.event('event_msg', dict(type='token_count', info=dict(last_token_usage=dict(total_tokens=tokens),
                     total_token_usage=dict(total_tokens=total), model_context_window=200_000)))

    def state(self, phase='ready', **kw):
        st = dict(last=time.time(), job=dict(id='1234567890abcdef', session='exact-id', phase=phase,
                  carry='Already sent the invoice; do not repeat.', written='now', asked=time.time(), **kw))
        atomic_json(context.file(self.root), st)
        return st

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
                self.assertEqual(job['tail'], [])
                self.assertIn('not completed', job['tail_deferred'])

    def test_ready_refresh_rechecks_new_personal_input_before_compact_dispatch(self):
        self.message('user', 'First request.'); self.message('assistant', 'First answer.')
        self.state(carry_turn='earlier-carry-turn')
        calls = 0
        def looks_idle(root):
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
            return any('Context carry-over' in c.args[1] for c in typed.call_args_list)
        self.assertTrue(quiet(52, 130_000))          # 52 minutes of a one-hour cache: refreshed while it holds
        self.assertEqual(context.read(context.file(self.root))['job']['reason'], 'quiet before its cache runs out')
        self.assertFalse(quiet(40, 130_000))         # too soon: the conversation may well go on
        self.assertFalse(quiet(58, 130_000))         # too late for the carry-over and the compaction to read it cached
        self.assertFalse(quiet(52, 110_000))         # too small to be worth losing any detail for
        # a program whose cache life colony doesn't know is never refreshed for quiet; the size threshold still is
        board.save_registry({'projects': [], 'settings': {'provider': 'codex', 'messaging': False}})
        self.assertIsNone(context.due(self.root, {}, 130_000, 1_000_000, time.time(), 52 * 60))
        self.assertEqual(context.due(self.root, {}, 700_000, 1_000_000, time.time(), 52 * 60), 'context threshold')

    def test_a_closed_topic_waits_for_the_turn_that_closed_it_then_compacts_with_its_line_carried(self):
        self.claude(400_000, stop='tool_use')
        told = context.close_topic(self.root, 'The send box is type and Enter; the person chose it.')
        self.assertIn('next pause', told)
        self.assert_refresh_waits()                  # mid-turn: nothing typed, and the closing is not dropped
        job = context.read(context.file(self.root))['job']
        self.assertEqual((job['phase'], job['closed']), ('ready', True))
        context.close_topic(self.root, 'R150, whether helpers compact too', parked=True)
        self.claude(401_000)
        with patch.object(context, 'safe', return_value=True), patch.object(console, 'type_into', return_value=True) as typed:
            context.tick(self.root)
        self.assertEqual(typed.call_args.args[1], '/compact ' + context.FOCUS)
        carry = context.read(context.file(self.root))['job']['carry']
        self.assertIn('- Settled: The send box is type and Enter', carry)
        self.assertIn('- Parked: R150, whether helpers compact too', carry)

    def test_a_closing_line_over_the_shared_room_is_told_how_much_room_is_left(self):
        self.claude(400_000)
        context.close_topic(self.root, 'x' * 2_900, parked=True)
        with self.assertRaises(ValueError) as refused:
            context.close_topic(self.root, 'The R8 rehearsal settled, and the voice with it.')
        room = context.CARRY_BUDGET - len((context.read(context.file(self.root))['job']['carry'] + '\n- Settled: ').encode())
        self.assertIn(f'to {room:,} bytes or fewer (it is 48)', str(refused.exception))
        self.assertIn('since the last pause hold', str(refused.exception))
        self.assertIn('next pause', context.close_topic(self.root, 'R8 settled.'), 'a line that fits the room is taken')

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

    def test_a_small_conversation_has_nothing_to_clear_and_an_empty_line_is_refused(self):
        self.claude(60_000)
        small = context.close_topic(self.root, 'Settled the voice.')
        self.assertIn('Nothing cleared, and this line is not kept', small, 'it writes nothing there, and says so')
        self.assertIn("your own files", small)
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

    def test_an_agent_moves_to_another_program_at_a_break_and_takes_its_conversation_there(self):
        # R189: the project's own agent moves programs, its carry-over and recent exchanges with it, no second project
        from colony import continuation, pool
        board.project_settings(self.root, {'provider': 'codex'})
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
        self.assertEqual(board.project_settings(self.root)[0]['provider'], 'claude')
        console.forget_conversation.assert_called_once_with(self.root, 'claude')
        console.reload.assert_called_once_with(self.root)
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

    def test_the_watchers_pass_refreshes_context(self):
        with patch.object(context, 'tick_all') as refresh, patch.object(monitor.Watcher, 'mail'), patch('colony.vision.observe_all'):
            watcher = monitor.Watcher(); watcher.tick(); refresh.assert_called_once()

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

    def test_claude_summary_carry_is_not_reinjected_but_verbatim_tail_survives(self):
        self.s['provider'] = 'claude'
        atomic_json(context.file(self.root, 'context-session.json'), self.s)
        self.state('prepared', tail=[dict(role='user', text='Keep the exact recent words.')], boundary=0)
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
                patch.object(mail, 'inbox', return_value=[]):
            self.assertTrue(context.safe(self.root))
            screen.return_value = {'state': 'working'}; self.assertFalse(context.safe(self.root))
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
        carry = 'Ω' * (context.CARRY_BUDGET // 2)      # the largest carry-over it takes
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
        payload = dict(self.payload, hook_event_name='Stop',
                       last_assistant_message='<colony-carry id="1234567890abcdef">' + 'x' * 3001 + '</colony-carry>')
        self.assertTrue(context.carry_reply(self.root, 'codex', payload))
        row = board.read(self.root, 'context-history.jsonl')[-1]
        self.assertEqual((row['status'], row['reason']), ('deferred', 'Carry-over was empty or too large (3,001 bytes).'))


class WaitingTest(unittest.TestCase):
    """R137: a check before each shell command turns back waiting on a clock, for both programs; a loop inside one
    command waits on its condition in a single step and goes through."""
    TURNED_BACK = ["sleep 30", "sleep 5s", "sleep 1m", "sleep 7.5", "sleep 1 2 3", "sleep infinity", "sleep 120",
                   "sleep 60 && tail -5 out.log", "sleep 45; grep -c ERROR out.log", "sleep 45 && grep -q ok log",
                   "(sleep 10; ls)", "x=$(sleep 6; date)", "cd x &&\nsleep 20\ncat log",
                   "for f in *.log; do echo $f; done; sleep 30; ls",
                   "while true; do for i in 1 2; do ls; done; done; sleep 60"]
    LET_THROUGH = ["sleep 3; curl -s http://127.0.0.1:8790/healthz", "sleep 2; pgrep -af colony", "sleep 2; curl -s x",
                   "cd x && sleep 4.9", "for f in *.log; do echo $f; done; sleep 2", "echo sleep 30",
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
            self.assertEqual(entries, [mine, ours, hand])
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
