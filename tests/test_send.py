"""Delivery acknowledgements against styled native input boxes, without native agents."""
from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import threading
import time
import unittest
from unittest.mock import patch

from colony import console, providers
from tests import patience

_REAL_SLEEP = time.sleep


class InputBox:
    """A Codex input box: long input becomes a preview and Enter may be swallowed."""
    def __init__(self, compressed=True, swallow=0, change=None):
        self.provider = providers.Codex()
        self.text = ''
        self.compressed = compressed
        self.swallow = swallow
        self.change = change
        self.alive = True
        self.visible = True
        self.choice = False
        self.buffer = ''
        self.enters = 0
        self.accepted = []
        self.typed = []
        self.guard = threading.Lock()
        self.slow = False
        self.redraws = 0

    def screen(self, name):
        if self.choice:
            return 'Needs approval\n› 1. Allow\n  2. Deny'
        if not self.visible:
            return 'Drawing the interface…'
        if self.redraws:
            self.redraws -= 1
            return 'Drawing the interface…'
        text = self.text
        if self.compressed and len(text) > 80:
            count = min(1024, len(text))
            # The real failure displayed a marker plus a normal suffix, wrapped
            # across a phone-width console; draft() reads its first prompt row.
            marker = f'[Pasted Content {count} chars]'
            suffix = text[count:]
            width = max(0, 43 - len(marker))
            text = ('\x1b[38;5;6m' + marker + '\x1b[39m' + suffix[:width]
                    + ('\n  ' + suffix[width:] if suffix[width:] else ''))
        elif '\n' in text:
            text = text.split('\n')[0]
        return '› ' + text + '\n  footer'

    def run(self, args, **kwargs):
        if args[:2] == ['tmux', 'capture-pane']:
            return subprocess.CompletedProcess(args, 0, self.screen('box'), '')
        if args[:2] == ['tmux', 'load-buffer']:
            self.buffer = kwargs.get('input', '')
        elif args[:2] == ['tmux', 'paste-buffer']:
            self.text += self.buffer
            self.typed.append(self.buffer)
            self.after_write()
        elif args[:2] == ['tmux', 'send-keys'] and '-X' not in args:
            if '-l' in args:
                self.typed.append(args[-1])
                for char in args[-1]:
                    self.text += char
                    if self.slow:
                        _REAL_SLEEP(.0001)
                self.after_write()
            elif args[-1] == 'Enter':
                self.enters += 1
                if self.change == 'unknown':
                    self.visible = False
                elif self.swallow:
                    self.swallow -= 1
                elif self.text:
                    self.accepted.append(self.text)
                    self.text = ''
        return subprocess.CompletedProcess(args, 0, '', '')

    def after_write(self):
        if self.change == 'choice-before-enter':
            self.choice = True
        elif self.change == 'dead-before-enter':
            self.alive = False
        elif self.change == 'unknown-before-enter':
            self.visible = False

    def on(self):
        stack = ExitStack()
        for target, name, value in [
                (console, 'provider', lambda _: self.provider),
                (console, 'running', lambda _: self.alive),
                (console, 'screen', self.screen),
                (console, 'unscroll', lambda _: None),
                (console, '_input_identity', lambda name: 'fixture-console:' + name),
                (console.subprocess, 'run', self.run),
                (console.time, 'sleep', lambda seconds: _REAL_SLEEP(min(seconds, .001)))]:
            stack.enter_context(patch.object(target, name, side_effect=value))
        return stack


class ClaudeInputBox(InputBox):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.provider = providers.ClaudeCode()

    def screen(self, name):
        text = self.text
        if len(text) > 800 or text.count('\n') > 2:
            lines = text.count('\n')
            text = '[Pasted text #3' + (f' +{lines} lines' if lines else '') + ']'
        return '──────────\n❯ ' + text + '\n──────────\n'


class WrappedClaudeInputBox(ClaudeInputBox):
    def screen(self, name):
        rows = textwrap.wrap(self.text, width=44) if self.text else ['']
        return ('Previous reply.\n' + '─' * 48 + '\n❯ ' + '\n  '.join(rows) + '\n' + '─' * 48
                + '\n  ⏵⏵ bypass permissions on (shift+tab to cycle)\n')


class ScrolledClaudeInputBox(ClaudeInputBox):
    """Claude Code's box in a narrow console (the person's phone attached at 48 columns): a long message wraps, and
    the box shows only its last rows, the prompt on the first of them (2026-11-02: the person's 710-character message
    sat there unsent, and every send after it stepped back from it as a draft)."""
    ROWS = 10

    def run(self, args, **kwargs):
        if args[:2] == ['tmux', 'send-keys'] and '-l' not in args and args[-1] == 'C-u':
            rows = textwrap.wrap(self.text, width=44)
            self.text = ' '.join(rows[:-1])          # C-e, C-u: the last row goes
            return subprocess.CompletedProcess(args, 0, '', '')
        return super().run(args, **kwargs)

    def screen(self, name):
        rows = (textwrap.wrap(self.text, width=44) if self.text else [''])[-self.ROWS:]
        return ('Previous reply.\n' + '─' * 48 + '\n❯\u00a0' + '\n  '.join(rows) + '\n' + '─' * 48
                + '\n  ⏵⏵ bypass permissions on (shift+tab to cycle)\n')


class OverflowClaudeInputBox(ScrolledClaudeInputBox):
    """Claude Code 2.1.329's box when a draft is taller than it (a 48-column console 16 rows high, seen 2026-11-20):
    the rule over it counts the rows scrolled away, and the `❯` row is one of them."""
    ROWS = 3

    def screen(self, name):
        rows = textwrap.wrap(self.text, width=44) if self.text else ['']
        if len(rows) <= self.ROWS:
            return super().screen(name)
        hidden = len(rows) - self.ROWS
        return ('Previous reply.\n' + f'─── ↑ {hidden} more ' + '─' * (38 - len(str(hidden))) + '\n  '
                + '\n  '.join(rows[-self.ROWS:]) + '\n' + '─' * 48 + '\n  ⏵⏵ bypass permissions on\n')


class SendTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, COLONY_BOARD_HOME=str(Path(self.tmp.name) / 'board'))
        env.start()
        self.addCleanup(env.stop)

    def test_long_single_line_preview_retries_swallowed_enter_and_accepts_once(self):
        text = 'a' * 1024 + ' original suffix ' * 8
        box = InputBox(swallow=1)
        with box.on():
            self.assertTrue(console.paste_into('box', text))
        self.assertEqual(box.accepted, [text])
        self.assertEqual(box.enters, 2)
        self.assertEqual(box.typed, [text])

    def test_permanently_stuck_preview_is_not_reported_sent(self):
        text = 's' * 1155
        box = InputBox(swallow=100)
        with box.on():
            self.assertFalse(console.paste_into('box', text))
        self.assertEqual(box.accepted, [])
        self.assertEqual(box.text, text)
        self.assertEqual(box.enters, 4)

    def test_missing_prompt_is_unknown_and_receives_no_retry(self):
        box = InputBox(change='unknown')
        with box.on():
            self.assertFalse(console.paste_into('box', 'the original message'))
        self.assertEqual(box.enters, 1)
        self.assertEqual(box.accepted, [])
        self.assertEqual(box.text, 'the original message')

    def test_transient_redraw_can_finish_without_being_mistaken_for_delivery(self):
        box = InputBox()
        box.text = 'pending'
        box.redraws = 1
        with box.on():
            self.assertTrue(console._sent('box', 'pending'))
        self.assertEqual(box.accepted, ['pending'])
        self.assertEqual(box.enters, 1)

    def test_choice_dead_and_unknown_before_initial_enter_are_left_alone(self):
        for change in ('choice-before-enter', 'dead-before-enter', 'unknown-before-enter'):
            with self.subTest(change=change):
                box = InputBox(change=change)
                with box.on():
                    self.assertFalse(console.paste_into('box', 'a message'))
                self.assertEqual(box.enters, 0)
                self.assertEqual(box.accepted, [])

    def test_retries_never_press_enter_in_a_choice_or_dead_console(self):
        for blocked in ('choice', 'dead'):
            with self.subTest(blocked=blocked):
                box = InputBox()
                box.text = 'pending'
                box.choice = blocked == 'choice'
                box.alive = blocked != 'dead'
                with box.on():
                    self.assertFalse(console._sent('box', 'pending'))
                self.assertEqual(box.enters, 0)

    def test_short_single_line_and_multiline_preserve_their_text(self):
        for text in ('A short message', 'first line\nsecond line', 'first line\n' + 'm' * 1200):
            with self.subTest(chars=len(text)):
                box = InputBox(swallow=1)
                with box.on():
                    self.assertTrue(console.paste_into('box', text))
                self.assertEqual(box.accepted, [text])
                self.assertEqual(box.typed, [text])

    def test_existing_human_draft_is_never_overwritten(self):
        box = InputBox()
        box.text = 'an existing draft'
        with box.on():
            self.assertFalse(console.paste_into('box', 'another message'))
        self.assertEqual(box.text, 'an existing draft')
        self.assertEqual(box.typed, [])
        self.assertEqual(box.enters, 0)

    def test_simultaneous_senders_arrive_as_two_whole_messages(self):
        box = InputBox()
        box.slow = True
        first = '[colony] ' + 'f' * 150
        second = 'the other message\nwith a second line'
        results = []
        with box.on():
            worker = threading.Thread(target=lambda: results.append(console.type_into('box', first)))
            worker.start()
            until = time.monotonic() + patience(2)
            while not box.text and time.monotonic() < until:
                _REAL_SLEEP(.001)
            results.append(console.paste_into('box', second))
            worker.join(timeout=patience(3))
        self.assertFalse(worker.is_alive())
        self.assertEqual(results, [True, True])
        self.assertEqual(box.accepted, [first, second])

    def test_claude_collapsed_pastes_use_the_same_guarded_send_sequence(self):
        for text in ('c' * 1155, 'first\nsecond\nthird\nfourth'):
            with self.subTest(chars=len(text)):
                box = ClaudeInputBox(swallow=1)
                with box.on():
                    self.assertTrue(console.paste_into('box', text))
                self.assertEqual(box.accepted, [text])
                self.assertEqual(box.enters, 2)

    def test_claude_wrapped_carry_and_human_input_are_not_choices_and_send_once(self):
        carry = ('(90bf5b9fb7b24adf) [colony] Continue the agreed checkpoint. '
                 'Keep the current conversation and verify the remaining work before reporting it complete. ')
        carry = (carry * 4)[:472]
        human = ('Please review the change and explain what happens when the board is restarted. '
                 'Keep the active conversation available and check the result on a phone. ' * 2)
        for text in (carry, human):
            with self.subTest(kind='carry' if text == carry else 'human'):
                box = WrappedClaudeInputBox()
                box.text = text
                screen = box.screen('box')
                self.assertIsNone(box.provider.choice(screen), 'physical input wraps are not menu options')
                self.assertIsNone(box.provider.choice('Old question\n❯ 1. Yes\n  2. No\n' + screen),
                                  'an older numbered choice cannot override the current typing box')
                with box.on():
                    self.assertTrue(console._sent('box', text))
                self.assertEqual(box.enters, 1)
                self.assertEqual(box.accepted, [text])
                self.assertEqual(box.provider.draft(box.screen('box')), '', 'acknowledge only the empty native box')

    LONG = ('I really don\u2019t wanna run huge token hungry tests. I wonder if there is some sort of extended framing '
            'that we can have on the saved artifact that would work for important things that the compaction might '
            'drop, such as items that the user wants to talk about, but I would argue that that seems to be a sloppy '
            'way of doing it and when the user wants to talk about something that isn\u2019t being currently '
            'addressed, it should probably just be a roadmap item and call it a day. ' * 2)

    def test_a_long_message_in_a_narrow_console_is_sent_though_the_box_shows_only_its_end(self):
        box = ScrolledClaudeInputBox()
        with box.on():
            self.assertTrue(console.type_into('box', self.LONG, _purpose='person'))
        self.assertEqual(box.accepted, [self.LONG])
        self.assertEqual(box.enters, 1)

    def test_a_message_of_the_persons_left_unsent_never_blocks_the_next(self):
        box = ScrolledClaudeInputBox(swallow=100)              # its Enter swallowed: the first stays in the box
        with box.on():
            self.assertFalse(console.type_into('box', self.LONG, _purpose='person'))
        self.assertEqual(box.text, self.LONG)
        box.swallow = 0
        with box.on():          # the board gave the first back to their Chat box as not sent: cleared here, not sent
            self.assertTrue(console.type_into('box', 'And a second thought.', _purpose='person'))
        self.assertEqual(box.accepted, ['And a second thought.'])
        box.swallow = 100
        with box.on():
            self.assertFalse(console.type_into('box', self.LONG, _purpose='person'))
        box.swallow = 0
        with box.on():                                          # sent again as it was: it goes once
            self.assertTrue(console.type_into('box', self.LONG, _purpose='person'))
        self.assertEqual(box.accepted, ['And a second thought.', self.LONG])
        self.assertEqual(box.text, '')

    def test_a_draft_scrolled_past_the_top_of_its_box_is_read_as_the_box_and_sent(self):
        # Claude Code 2.1.329 counts the rows scrolled away in the rule over the box, its ❯ row among them
        # (2026-11-20: read as no box, the person's message was typed and never given its Enter)
        box = OverflowClaudeInputBox()
        box.text = self.LONG
        shown = box.provider.draft(box.screen('box'))
        self.assertTrue(shown and console._input_normal(self.LONG).endswith(console._input_normal(shown)), shown)
        self.assertNotIn('bypass', shown)
        self.assertEqual(box.provider.classify(box.screen('box')), 'idle')
        box.text = ''
        with box.on():
            self.assertTrue(console.type_into('box', self.LONG, _purpose='person'))
        self.assertEqual(box.accepted, [self.LONG])
        self.assertEqual(box.enters, 1)

    def test_a_message_left_scrolled_in_its_box_never_blocks_the_next(self):
        box = OverflowClaudeInputBox(swallow=100)
        with box.on():
            self.assertFalse(console.type_into('box', self.LONG, _purpose='person'))
        self.assertEqual(box.text, self.LONG)
        box.swallow = 0
        with box.on():
            self.assertTrue(console.type_into('box', 'And a second thought.', _purpose='person'))
        self.assertEqual(box.accepted, ['And a second thought.'])

    def test_claude_unnumbered_menus_below_rules_still_block_owned_sends(self):
        rule = '─' * 48
        for suffix in ('', '\n' + rule):
            screen = (rule + '\n❯ No, exit\n  Yes, I trust this folder' + suffix
                      + '\n\nEnter to confirm · ↑/↓ to navigate · Esc to cancel')
            with self.subTest(closing_rule=bool(suffix)):
                provider = providers.ClaudeCode()
                self.assertEqual(provider.choice(screen)[1:], (['No, exit', 'Yes, I trust this folder'], 0))
                box = WrappedClaudeInputBox()
                box.text = 'No, exit'
                with box.on(), patch.object(console, 'screen', return_value=screen):
                    self.assertFalse(console._sent('box', box.text))
                self.assertEqual(box.enters, 0)


class OutboxTest(unittest.TestCase):
    """The person's messages a console didn't take (R180, their idea, 2026-11-20): each waits, in the order sent, and
    goes in by itself once its console takes it; a draft typed at the console and left there goes first."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, COLONY_BOARD_HOME=str(Path(self.tmp.name) / 'board'))
        env.start()
        self.addCleanup(env.stop)
        self.root = Path(self.tmp.name) / 'plants'
        (self.root / '.board').mkdir(parents=True)
        self.went = []

    def on(self, box, at=1000.0):
        from colony import board, hibernate, outbox
        stack = box.on()
        self.clock = [at]
        for target, name, value in [(console, 'session_name', lambda root: 'box'),
                                    (hibernate, 'asleep', lambda root: False),
                                    (board, 'sent_on', lambda root, text, cc=(), words='', began=None, fwd=None: self.went.append(text)),
                                    (outbox.time, 'time', lambda: self.clock[0])]:
            stack.enter_context(patch.object(target, name, side_effect=value))
        return stack

    def test_what_waits_goes_in_by_itself_in_the_order_sent_once_its_console_takes_it(self):
        from colony import outbox
        box = InputBox()
        for words in ('First.', 'Second.', 'Third.'):
            outbox.put(self.root, words, 'its console is asking you something.')
        box.choice = True                                      # a choice on screen: nothing typed into it
        with self.on(box):
            self.assertEqual(outbox.deliver(self.root), [])
        self.assertEqual(box.typed, [])
        self.assertIn('asking you something', outbox.waiting(self.root)[0]['why'])
        box.choice = False
        with self.on(box):
            self.assertEqual([r['text'] for r in outbox.deliver(self.root)], ['First.', 'Second.', 'Third.'])
        self.assertEqual(box.accepted, ['First.', 'Second.', 'Third.'], 'each once, in order')
        self.assertEqual(self.went, ['First.', 'Second.', 'Third.'])
        self.assertEqual(outbox.waiting(self.root), [])
        self.assertFalse((self.root / '.board' / 'outbox.json').exists())

    def test_a_draft_left_at_the_console_is_sent_first_once_it_has_stayed_the_same_a_minute(self):
        from colony import outbox
        box = InputBox(compressed=False)
        box.text = 'a thought typed at the console'
        outbox.put(self.root, 'From Chat.', 'something is typed in its console.')
        with self.on(box, at=1000.0):
            outbox.deliver(self.root)
            self.assertIn('Left as it is for a minute', outbox.waiting(self.root)[0]['why'])
            self.clock[0] = 1030.0
            outbox.deliver(self.root)
            self.assertEqual(box.enters, 0, 'not yet: it may still be being typed')
            box.text += ', and more'                           # typed into since: its minute starts again
            outbox.deliver(self.root)
            self.clock[0] = 1065.0
            outbox.deliver(self.root)
            self.assertEqual(box.enters, 0)
            self.clock[0] = 1091.0
            outbox.deliver(self.root)
            self.assertEqual(box.accepted, ['a thought typed at the console, and more'], 'sent with an Enter')
            outbox.deliver(self.root)
        self.assertEqual(box.accepted, ['a thought typed at the console, and more', 'From Chat.'], 'then what waited')
        self.assertEqual(self.went, ['From Chat.'], 'the draft was never the person\'s Chat message')

    def test_a_command_typed_at_the_console_is_never_sent_for_them(self):
        from colony import outbox
        box = InputBox(compressed=False)
        box.text = '/compact'
        outbox.put(self.root, 'From Chat.', '')
        with self.on(box, at=1000.0):
            outbox.deliver(self.root)
            self.clock[0] = 5000.0
            outbox.deliver(self.root)
        self.assertEqual((box.enters, box.accepted), (0, []))
        self.assertIn('a command is typed in its console', outbox.waiting(self.root)[0]['why'])

    def test_one_taken_back_never_goes_and_one_going_in_cannot_be_taken(self):
        from colony import outbox
        box = InputBox()
        first = outbox.put(self.root, 'Never mind.', '')
        second = outbox.put(self.root, 'This one.', '')
        self.assertEqual(outbox.take(self.root, first['id'])['text'], 'Never mind.')
        self.assertIsNone(outbox.take(self.root, first['id']))
        outbox._mark(self.root, second['id'], going=True)
        self.assertIsNone(outbox.take(self.root, second['id']), 'going in now: not taken')
        outbox._mark(self.root, second['id'], going=None)
        with self.on(box):
            outbox.deliver(self.root)
        self.assertEqual(box.accepted, ['This one.'])

    def test_colonys_own_typing_left_in_the_box_is_typed_again_never_sent_as_a_draft(self):
        # the message it typed and whose Enter didn't take: cleared and typed again by the next try, never counted
        # as a draft of the person's, so never given a second Enter of its own (it would go twice)
        from colony import outbox
        box = ScrolledClaudeInputBox(swallow=4)
        outbox.put(self.root, 'From Chat.', '')
        with self.on(box, at=1000.0):
            outbox.deliver(self.root)
            self.assertEqual(box.text, 'From Chat.')
            self.assertIn("didn't take it yet", outbox.waiting(self.root)[0]['why'])
            self.clock[0] = 2000.0
            box.swallow = 0
            outbox.deliver(self.root)
        self.assertEqual(box.accepted, ['From Chat.'], 'once')
        self.assertEqual(self.went, ['From Chat.'])
