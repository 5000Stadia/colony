"""Adoption is persistent policy, independent of provider launch syntax."""
import copy
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from colony import board, selection, providers


class SelectionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, COLONY_BOARD_HOME=self.tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.a = {'model': 'a-1', 'effort': 'low', 'why': 'Measured'}
        self.b = {'model': 'b-2', 'effort': 'high', 'why': 'Measured'}
        self.picks = {'test:main': self.a, 'test:consultant': self.a}
        class Provider(providers.Provider):
            label = 'Test provider'
            models = [('a-1', 'A'), ('b-2', 'B')]
            efforts = ['low', 'high']
            own_defaults = lambda s: {'model': 'a-1', 'effort': 'low'}
        for target, name, value in ((providers, 'PROVIDERS', {'test': Provider()}),
                                    (providers, 'usable', lambda p: True),
                                    (providers, 'DEFAULT', 'test'),
                                    (selection, 'ROLES', ('main', 'consultant')),
                                    (selection.bench, 'token_price', lambda m: (1, 2) if m == 'a-1' else (2, 4)),
                                    (selection, 'recommendations', lambda s: {k: copy.deepcopy(v) for k, v in self.picks.items()
                                     if v['model'] not in s['rejected'] and selection.pair(v) not in s['blocked'].get(k, [])})):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        reg = board.registry()
        reg['roots'] = []
        reg['settings']['model_adoption'] = 'ask'
        board.save_registry(reg)

    def test_ask_holds_launch_choice_and_groups_all_roles_across_restarts(self):
        selection.reconcile()
        self.picks = {k: self.b for k in self.picks}
        first = selection.reconcile()
        self.assertEqual(selection.auto('test', 'main')['model'], 'a-1')
        proposal = first['pending']['b-2']
        self.assertEqual(set(proposal['roles']), {'test:main', 'test:consultant'})
        self.assertEqual(selection.reconcile()['pending']['b-2']['id'], proposal['id'])
        selection.decide('b-2', proposal['id'], 'approve')
        self.assertEqual(selection.auto('test', 'consultant')['model'], 'b-2')
        self.assertFalse(selection.read()['pending'])

    def test_rejection_survives_restart_and_automatic_policy(self):
        selection.reconcile()
        self.picks['test:main'] = self.b
        st = selection.reconcile()
        selection.decide('b-2', st['pending']['b-2']['id'], 'reject')
        reg = board.registry()
        reg['settings']['model_adoption'] = 'automatic'
        board.save_registry(reg)
        self.assertEqual(selection.reconcile()['accepted']['test:main']['model'], 'a-1')
        self.assertFalse(selection.read()['pending'])

    def test_automatic_return_restores_all_roles_without_pins(self):
        selection.reconcile()
        reg = board.registry()
        reg['settings']['model_adoption'] = 'automatic'
        board.save_registry(reg)
        self.picks = {k: self.b for k in self.picks}
        st = selection.reconcile()
        event = st['history'][-1]
        self.assertEqual(event['prices'], {'before': [1, 2], 'after': [2, 4]})
        selection.rollback(event['id'])
        self.assertTrue(all(v['model'] == 'a-1' for v in selection.read()['accepted'].values()))
        self.assertFalse(selection.auto('test', 'main')['own'])

    def test_effort_return_does_not_exclude_the_model_or_reapply_change(self):
        selection.reconcile()
        self.picks['test:main'] = dict(self.a, effort='high')
        st = selection.reconcile()
        selection.rollback(st['history'][-1]['id'])
        self.assertEqual(selection.reconcile()['accepted']['test:main']['effort'], 'low')
        self.assertNotIn('a-1', selection.read()['rejected'])
        self.assertEqual(selection.auto('test', 'consultant')['model'], 'a-1')

    def test_return_can_be_reversed_but_an_old_button_cannot_replay(self):
        selection.reconcile()
        self.picks['test:main'] = dict(self.a, effort='high')
        st = selection.reconcile()
        upgrade = st['history'][-1]['id']
        st = selection.rollback(upgrade)
        returned = st['history'][-1]['id']
        with self.assertRaisesRegex(ValueError, 'changed again'):
            selection.rollback(upgrade)
        selection.rollback(returned)
        self.assertEqual(selection.reconcile()['accepted']['test:main']['effort'], 'high')

    def test_stale_approval_cannot_accept_changed_effort(self):
        selection.reconcile()
        self.picks['test:main'] = self.b
        old = selection.reconcile()['pending']['b-2']['id']
        self.picks['test:main'] = dict(self.b, effort='low')
        with self.assertRaisesRegex(ValueError, 'changed'):
            selection.decide('b-2', old, 'approve')
        self.assertEqual(selection.auto('test', 'main')['model'], 'a-1')

    def test_real_pin_survives_adoption_and_invalid_family_is_not_launched(self):
        selection.reconcile()
        self.assertEqual(selection.resolve('test', 'main', self.b)['model'], 'b-2')
        with self.assertRaises(selection.Unavailable):
            selection.resolve('test', 'main', {'model': 'opus'})

    def test_a_short_name_that_names_one_model_resolves_to_it(self):
        selection.reconcile()
        self.assertEqual(selection.resolve('test', 'main', {'model': 'b'})['model'], 'b-2')
        with patch.object(providers, 'available', lambda p: [('x-opus-1', 'x'), ('x-sonnet-1', 'x')]):
            self.assertEqual(selection.concrete('test', {'model': 'opus'})['model'], 'x-opus-1')
            self.assertIsNone(selection.concrete('test', {'model': 'x'}), 'a name that fits two models stays unresolved')

    def test_read_recovers_backup_but_never_resets_an_unreadable_ledger(self):
        selection.reconcile()
        self.picks['test:main'] = self.b
        selection.reconcile()
        path = Path(self.tmp.name) / 'model-selection.json'
        path.write_text('broken')
        self.assertEqual(selection.read()['accepted']['test:main']['model'], 'a-1')
        path.with_suffix('.backup').write_text('broken too')
        self.assertIn('recovery', selection.read())
        self.assertTrue(selection.reconcile()['pending'])

    def test_a_retired_roles_seat_is_dropped_and_live_seats_stay(self):
        selection.reconcile()
        with selection.transaction() as state:
            state['accepted']['test:runtime'] = dict(self.a)
        accepted = selection.reconcile()['accepted']
        self.assertNotIn('test:runtime', accepted)
        self.assertEqual(set(accepted), {'test:main', 'test:consultant'})


from tests.test_board import BoardBase


class IntegrationTest(BoardBase):
    def test_inactive_codex_roles_reconcile_without_changing_the_running_provider(self):
        board.set_setting('provider', 'claude')
        def picked(family, role, entries, **kwargs):
            return {'model': 'gpt-6-astra' if family == 'codex' else 'claude-opus-5-5',
                    'effort': 'xhigh' if role == 'consultant' else 'high', 'why': 'Fixture role policy'}
        with patch.object(providers, 'usable', return_value=True), \
                patch.object(selection.bench, 'standings', return_value=[]), \
                patch.object(selection.bench, 'role_pick', side_effect=picked):
            selection.reconcile()
            with selection.transaction() as state:
                for role in ('consultant', 'main'):
                    state['accepted']['codex:' + role]['effort'] = 'medium'
            settled = selection.reconcile()
            self.assertEqual(settled['accepted']['codex:consultant']['effort'], 'xhigh')
            self.assertEqual(settled['accepted']['codex:main']['effort'], 'high')
            self.assertEqual(board.registry()['settings']['provider'], 'claude')
            self.assertEqual(selection.main()['model'], 'claude-opus-5-5')

    def test_legacy_form_pins_and_aliases_migrate_once_real_pins_survive(self):
        root = self.root
        (root / '.board').mkdir(exist_ok=True)
        settings = root / '.board' / 'settings.json'
        settings.write_text(json.dumps({'model': 'claude-opus-5-5', 'effort': 'high'}))
        provider = providers.get('claude')
        with patch.object(provider, 'own_defaults', return_value={'model': 'claude-opus-5-5', 'effort': 'high'}):
            selection.migrate(root)
            self.assertNotIn('model', board.project_settings(root)[1])
            self.assertEqual(board.read(root, 'model-migrations.jsonl')[0]['before']['model'], 'claude-opus-5-5')
            board.project_settings(root, {'model': 'claude-opus-5-5', 'effort': 'high'})
            selection.migrate(root)
            self.assertEqual(selection.main(root)['model'], 'claude-opus-5-5')
            self.assertTrue(selection.main(root)['own'], 'later deliberate same-value pin survives')
        settings.write_text(json.dumps({'model': 'claude-sonnet-5', 'effort': 'low'}))
        selection.migrate(root)
        self.assertEqual(selection.main(root)['model'], 'claude-sonnet-5')
        settings.write_text(json.dumps({'model': 'opus'}))
        selection.bench.set_plan(root, 'routine', 'sonnet', 'high')
        selection.migrate(root)
        self.assertFalse(selection.main(root)['own'])
        self.assertNotIn('routine', selection.bench.plan(root))

    def test_global_and_project_pins_are_scoped_to_their_provider(self):
        board.set_setting('model', 'claude-opus-5-5')
        board.set_setting('effort', 'high')
        board.project_settings(self.root, {'provider': 'codex'})
        self.assertTrue(selection.main(self.root)['model'].startswith('gpt-'))
        board.set_setting('provider', 'codex')
        board.set_setting('model', 'gpt-6-astra')
        board.set_setting('effort', 'max')
        board.set_setting('provider', 'claude')
        self.assertEqual(selection.main()['model'], 'claude-opus-5-5')

    def test_proposal_includes_pinned_project_and_cannot_leak_to_monitor_queue(self):
        from colony import console
        board.track(self.root)
        board.project_settings(self.root, {'model': 'claude-sonnet-5', 'effort': 'low'})
        board.set_setting('model_adoption', 'ask')
        candidate = {'model': 'claude-opus-5-5', 'effort': 'high', 'why': 'Highest measured score'}
        with patch.object(selection.bench, 'role_pick', return_value=candidate):
            state = selection.reconcile()
            proposal = state['pending']['claude-opus-5-5']
            self.assertTrue(any(s['pinned'] for c in proposal['roles'].values() for s in c['seats']))
            page = board.needs_you(board.registry())
            self.assertIn('claude-opus-5-5', page)
            self.assertIn('Your pin stays', page)
            self.assertFalse(board.gates(self.root))
            self.assertNotIn('model', {i['kind'] for i in board.waiting_items(self.root)})
            selection.decide('claude-opus-5-5', proposal['id'], 'approve')
            self.assertEqual(selection.main(self.root)['model'], 'claude-sonnet-5')
            with patch.object(console, 'COMMAND', None):
                self.assertIn('--model claude-sonnet-5 --effort low', console.command('plants', self.root))

    def test_unavailable_accepted_model_uses_concrete_replacement_with_visible_question(self):
        selection.reconcile()
        board.set_setting('model_adoption', 'ask')
        original = providers.available
        def catalog(provider):
            return [('claude-opus-5-5', 'Opus')] if providers.key(provider) == 'claude' else original(provider)
        candidate = {'model': 'claude-opus-5-5', 'effort': 'high', 'why': 'Measured'}
        with patch.object(providers, 'available', side_effect=catalog), \
                patch.object(selection, 'recommendations', side_effect=lambda state: {
                    'claude:' + role: candidate for role in selection.ROLES
                } if candidate['model'] not in state['rejected'] else {}):
            choice = selection.auto('claude', 'main')
            self.assertEqual(choice['model'], 'claude-opus-5-5')
            pending = selection.read()['pending']['claude-opus-5-5']
            self.assertIn('unavailable', pending['emergency'])
            self.assertIn('already in use', board.model_changes())

    def test_project_settings_http_auto_does_not_pin_when_saving_safe_pause(self):
        import threading
        import urllib.request
        import urllib.parse
        from http.server import ThreadingHTTPServer
        board.track(self.root)
        server = ThreadingHTTPServer(('127.0.0.1', 0), board.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f'http://127.0.0.1:{server.server_address[1]}'
            form = {'p': '0', 'model_pick': 'auto', 'provider': 'claude', 'safe_pause': '90'}
            with urllib.request.urlopen(urllib.request.Request(url + '/project-settings', data=urllib.parse.urlencode(form).encode())):
                pass
            self.assertNotIn('model', board.project_settings(self.root)[1])
            self.assertFalse(selection.main(self.root)['own'])
            self.assertEqual(board.project_settings(self.root)[1]['safe_pause'], '90')
        finally:
            server.shutdown()
            server.server_close()

    def test_consultant_and_codex_helpers_use_the_same_accepted_pairs(self):
        from colony import bench, console, consult
        board.track(self.root)
        with patch.object(console, 'COMMAND', None):
            self.assertEqual(consult.pick('codex')[:2], tuple(selection.pair(selection.auto('codex', 'consultant')).values()))
            board.project_settings(self.root, {'provider': 'codex'})
            bench.write_helpers(self.root)
            cmd = console.command('plants', self.root)
            main = selection.main(self.root)
            self.assertIn(main['model'], cmd)
            self.assertIn(main['effort'], cmd)
            for role, filename in [('routine', 'routine'), ('step-up', 'stepup'), ('chores', 'chores'), ('rote', 'rote')]:
                chosen = selection.helper(self.root, role)
                contents = (self.root / '.codex' / 'agents' / f'colony-{filename}.toml').read_text()
                self.assertIn(chosen['model'], contents)
                self.assertIn(chosen['effort'], contents)

    def test_new_question_token_tracks_a_pin_change_and_prices_are_visible(self):
        board.track(self.root)
        board.set_setting('model_adoption', 'ask')
        candidate = {'model': 'claude-opus-5-5', 'effort': 'high', 'why': 'Measured'}
        with patch.object(selection.bench, 'role_pick', return_value=candidate), \
                patch.object(selection.bench, 'token_price', side_effect=lambda m: (2, 8) if m == candidate['model'] else (1, 4)):
            old = selection.reconcile()['pending'][candidate['model']]['id']
            board.project_settings(self.root, {'model': 'claude-sonnet-5', 'effort': 'high'})
            with self.assertRaisesRegex(ValueError, 'changed'):
                selection.decide(candidate['model'], old, 'approve')
            page = board.model_changes(pending_only=True)
            self.assertIn('+100%', page)
            self.assertIn('USD per million tokens', page)
            self.assertEqual(selection.main(self.root)['model'], 'claude-sonnet-5')


if __name__ == '__main__':
    unittest.main()


class December14TargetsTest(BoardBase):
    # The runnable Dec 14 AA scores and USD per task, from low through max.
    market = {
        'claude': {
            'claude-fable-5-2': [(54, 3.10), (56, 3.80), (62, 9.08), (62, 14.83), (65, 26.54)],
            'claude-haiku-5-5': [(19, 0.12), (25, 0.34), (30, 0.66), (35, 1.09), (37, 1.87)],
            'claude-opus-5-5': [(35, 0.98), (48, 2.45), (52, 3.46), (58, 6.05), (59, 10.04)],
            'claude-sonnet-5-5': [(26, 0.51), (31, 0.78), (41, 1.64), (50, 4.09), (55, 10.02)],
        },
        'codex': {
            'gpt-6-luna': [(10, 0.0056), (18, 0.0459), (21, 0.0845), (23, 0.14), (28, 0.20)],
            'gpt-6.1-terra': [(29, 0.0713), (38, 0.17), (43, 0.26), (45, 0.40), (51, 0.96)],
            'gpt-6.2-sol': [(41, 0.18), (52, 0.41), (55, 0.56), (56, 0.65), (57, 1.01)],
            'gpt-6.3-astra': [(43, 0.39), (57, 1.01), (61, 1.95), (62, 2.74), (64, 6.13)],
        },
    }

    def setUp(self):
        super().setUp()
        from colony import bench, usage
        levels = ('low', 'medium', 'high', 'xhigh', 'max')
        self.entries = [dict(model=model, pair=dict(model=model, effort=effort, family=family,
                                                   score=score, cost=cost, version='v5'))
                        for family, models in self.market.items() for model, results in models.items()
                        for effort, (score, cost) in zip(levels, results)]
        for obj, name, value in (
                (usage, 'reading', lambda k: None),
                (bench, 'standings', lambda: self.entries),
                (providers, 'available', lambda p: [(m, m) for m in self.market[providers.key(p)]]),
                (providers, 'efforts_of', lambda p, m: levels),
                (providers, 'usable', lambda p: True),
                (usage, 'scarce', lambda f: {'claude-fable-5-2': 'Fable'} if f == 'claude' else {})):
            patcher = patch.object(obj, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_new_lead_compares_exact_efforts_before_wiring_and_stays_auto(self):
        from colony import console
        root = self.root.parent / 'start'
        root.mkdir()
        board.track(root)
        self.assertEqual(providers.key(providers.of(root)), 'codex')
        self.assertTrue((root / 'AGENTS.md').is_file())
        self.assertEqual(board.program_mode(root), 'auto')
        self.assertFalse(board.project_settings(root)[1].get('model'))
        self.assertEqual(selection.pair(selection.main(root)), {'model': 'gpt-6.3-astra', 'effort': 'max'})
        self.assertEqual(selection.auto('codex', 'main')['effort'], 'high')
        self.assertEqual(selection.helper(root, 'routine')['effort'], 'xhigh')
        with patch.object(console, 'COMMAND', None):
            command = console.command('start', root)
            self.assertIn('gpt-6.3-astra', command)
            self.assertIn('max', command)
        with patch.object(selection, 'first_lead', side_effect=AssertionError):
            board.track(root)
        self.assertEqual(selection.main(root)['effort'], 'max')
        board.project_settings(root, {'model': 'gpt-6.2-sol', 'effort': 'low'})
        self.assertEqual(selection.main(root)['effort'], 'low')
        board.project_settings(root, {'model': '', 'effort': '', 'auto_balance': 4})
        self.assertEqual(selection.main(root)['model'], 'gpt-6.2-sol')

    def test_new_lead_uses_intelligence_first_cost_only_for_a_tie(self):
        opus = next(e['pair'] for e in self.entries if e['model'] == 'claude-opus-5-5' and e['pair']['effort'] == 'max')
        opus.update(score=65, cost=20)
        self.assertEqual(selection.first_lead(self.root), 'claude')
        opus['score'] = 64
        self.assertEqual(selection.first_lead(self.root), 'codex')
        opus['cost'] = 1
        self.assertEqual(selection.first_lead(self.root), 'claude')

    def test_new_lead_respects_caps_declines_and_explicit_settings(self):
        from colony import usage
        with patch.object(usage, 'builds_stop', side_effect=lambda k: k == 'codex'):
            self.assertEqual(selection.first_lead(self.root), 'claude')
        with patch.object(usage, 'spent', side_effect=lambda k: ['gpt-6.3-astra'] if k == 'codex' else []):
            self.assertEqual(selection.first_lead(self.root), 'claude')
        with selection.transaction() as state:
            state['rejected'].append('gpt-6.3-astra')
        self.assertEqual(selection.first_lead(self.root), 'claude')
        board.project_settings(self.root, {'provider': 'codex'})
        self.assertIsNone(selection.first_lead(self.root))
        self.assertEqual(providers.key(providers.of(self.root)), 'codex')

    def test_new_lead_respects_missing_capacity_and_requires_approval_before_switching(self):
        from colony import usage
        with patch.object(usage, 'reading', side_effect=lambda k: None if k == 'codex' else
                          {'windows': {'weekly': {'used': 25, 'resets_at': None}}}):
            self.assertEqual(selection.first_lead(self.root), 'claude')
        selection.reconcile()
        board.set_setting('model_adoption', 'ask')
        # A new measured model outranks both accepted leads, but still awaits adoption.
        with patch.dict(self.market['claude'], {'claude-next': []}):
            self.entries.append(dict(model='claude-next', pair=dict(model='claude-next', effort='max',
                                     family='claude', score=69, cost=5, version='v5')))
            self.assertEqual(selection.first_lead(self.root), 'codex')
            pending = selection.read()['pending']['claude-next']
            self.assertIn('claude:main@pool', pending['roles'])
            selection.decide('claude-next', pending['id'], 'approve')
            self.assertEqual(selection.first_lead(self.root), 'claude')

    def test_balanced_auto_uses_the_shared_knee_and_role_ceilings(self):
        state = selection.reconcile()
        expected = {
            'claude': {'main': ('claude-opus-5-5', 'xhigh', 58), 'routine': ('claude-opus-5-5', 'xhigh', 58),
                       'chores': ('claude-opus-5-5', 'high', 52), 'rote': ('claude-haiku-5-5', 'low', 19),
                       'step-up': ('claude-fable-5-2', 'max', 65), 'consultant': ('claude-fable-5-2', 'max', 65)},
            'codex': {'main': ('gpt-6.3-astra', 'high', 61), 'routine': ('gpt-6.2-sol', 'xhigh', 56),
                      'chores': ('gpt-6.2-sol', 'high', 55), 'rote': ('gpt-6-luna', 'low', 10),
                      'step-up': ('gpt-6.3-astra', 'max', 64), 'consultant': ('gpt-6.3-astra', 'max', 64)},
        }
        targets = {'main': 59.5, 'routine': 57.25, 'chores': 55, 'rote': None, 'step-up': 65, 'consultant': 65}
        for family, roles in expected.items():
            for role, pair_and_score in roles.items():
                with self.subTest(family=family, role=role):
                    chosen = state['accepted'][selection.key(family, role)]
                    evidence = chosen['evidence']
                    self.assertEqual((chosen['model'], chosen['effort'], evidence['score']), pair_and_score)
                    self.assertEqual(evidence['target'], targets[role])
                    self.assertEqual(evidence['floor'], 55)
                    self.assertEqual(evidence['ceiling'], 65 if role in selection.TOP else 64)
        self.assertIn('Target 57.25, floor 55.00, ceiling 64.00', selection.auto('codex', 'routine')['why'])

    def test_usage_previews_every_tier_without_changing_the_saved_choice(self):
        state = selection.reconcile()
        settings = board.registry()['settings']
        page = board.auto_balance_fields(preview=True)
        self.assertIn("Preview balance", page)
        self.assertNotIn("name='auto_balance'", page)
        self.assertNotIn("balance-workload", page)
        self.assertNotIn("<form", page)
        rows = r"<tr data-family='([^']+)' data-role='([^']+)' data-pick='([^']*)'"
        self.assertEqual(re.findall(rows, page), re.findall(rows, board.auto_balance_fields()))
        self.assertEqual(len(re.findall(rows, page)), 7 * 2 * len(selection.ROLES))
        for role in selection.ROLES:
            self.assertIn(f"data-guide='{role}'", page)
        self.assertIn('Target 59.5 · Bend 55 · Ceiling 64', page)
        self.assertEqual(selection.read(), state)
        self.assertEqual(board.registry()['settings'], settings)
        with patch.object(selection.bench, 'standings', return_value=[]):
            self.assertIn('graph needs a measured', board.auto_balance_fields(preview=True))

    def test_one_step_on_either_side_of_balanced_moves_the_targets_by_a_sixth_of_the_span(self):
        state = selection.empty()
        by_role = selection.pools(state)
        expected = {
            2: {'main': (61, 'gpt-6.3-astra', 'high'), 'routine': (58.75, 'gpt-6.2-sol', 'max'),
                'chores': (56.5, 'gpt-6.2-sol', 'high')},
            4: {'main': (58, 'gpt-6.2-sol', 'xhigh'), 'routine': (55.75, 'gpt-6.2-sol', 'high'),
                'chores': (53.5, 'gpt-6.2-sol', 'medium')},
        }
        for balance, roles in expected.items():
            for role, want in roles.items():
                with self.subTest(balance=balance, role=role):
                    pick = selection.recommended('codex', role, balance, by_role, ())
                    self.assertEqual((pick['evidence']['target'], pick['model'], pick['effort']), want)
            for role in selection.TOP:
                pick = selection.recommended('codex', role, balance, by_role, ())
                self.assertEqual(pick['evidence']['target'], 65)

    def test_main_keeps_its_best_buy_in_the_spread_and_moves_when_it_leaves(self):
        # Balanced would pick Opus xhigh from scratch. Opus max remains in the spread after the slider moves back.
        board.set_setting('auto_balance', '2')
        self.assertEqual(selection.auto('claude', 'main')['effort'], 'max')
        before = [row for row in selection.read()['history'] if row['role'] == 'claude:main']
        board.set_setting('auto_balance', '3')
        main = selection.auto('claude', 'main')
        self.assertEqual((main['effort'], main['evidence']['target']), ('max', 59.5))
        self.assertEqual([row for row in selection.read()['history'] if row['role'] == 'claude:main'], before)
        board.set_setting('auto_balance', '6')
        self.assertEqual(selection.auto('claude', 'main')['effort'], 'high')

    def test_main_replaces_a_dominated_pair_even_inside_the_spread(self):
        board.set_setting('auto_balance', '2')
        self.assertEqual(selection.auto('claude', 'main')['effort'], 'max')
        sonnet = next(e['pair'] for e in self.entries if e['model'] == 'claude-sonnet-5-5' and e['pair']['effort'] == 'max')
        sonnet.update(score=60, cost=5)
        selection.reconcile()
        self.assertEqual(selection.auto('claude', 'main')['model'], 'claude-sonnet-5-5')

    def test_auto_reconciles_the_previous_policy_through_the_accepted_ledger(self):
        selection.reconcile()
        ident = selection.key('codex', 'routine')
        with selection.transaction() as state:
            state.pop('policy')
            state['accepted'][ident].update(effort='high', policy='intelligence-goal-v2',
                                             evidence={'score': 55, 'cost': 0.56, 'target': 53})
        self.assertEqual(selection.auto('codex', 'routine')['effort'], 'xhigh')
        [change] = selection.read()['history'][-1:]
        self.assertEqual(change['role'], ident)
        self.assertEqual(change['before']['effort'], 'high')
        self.assertEqual(change['after']['effort'], 'xhigh')


class GoalSliderTest(BoardBase):
    def setUp(self):
        super().setUp()
        from colony import bench, intelligence
        self.bench = bench
        rows = intelligence.records(json.loads(Path(bench.__file__).with_name('data').joinpath('aa-pairs.json').read_text()))
        models = [('claude','claude-opus-5-5'), ('claude','claude-sonnet-5-5'),
                  ('codex','gpt-6-astra'), ('codex','gpt-6.1-sol')]
        levels = ['low','medium','high','xhigh','max']
        lineup = [(f,m,m,levels) for f,m in models]
        for obj,name,value in [(bench,'records',lambda: rows), (bench,'lineup',lambda: lineup),
                               (providers,'available',lambda p: [(m,m) for f,m in models if f==providers.key(p)]),
                               (providers,'efforts_of',lambda p,m: levels)]:
            patcher=patch.object(obj,name,value);patcher.start();self.addCleanup(patcher.stop)
        board.track(self.root)
        board.project_settings(self.root, {'provider':'codex'})
        self.other=Path(self.tmp.name)/'other'
        self.other.mkdir()
        board.project_settings(self.other, {'provider':'codex'})
        board.track(self.other)
        selection.reconcile()

    def test_project_slider_changes_main_helpers_only_for_that_project(self):
        self.assertEqual(selection.main(self.root)['effort'],'xhigh')
        board.project_settings(self.root, {'auto_balance':'6'})
        self.assertEqual(selection.main(self.root)['effort'],'high')
        self.assertEqual(selection.main(self.other)['effort'],'xhigh')
        ident=selection.key('codex','main',self.root)
        affected=selection.affected(ident, None, selection.main(self.root))
        self.assertEqual([s['root'] for s in affected],[str(self.root)])
        board.project_settings(self.root, {'auto_balance':''})
        self.assertEqual(selection.main(self.root)['effort'],'xhigh')

    def test_slider_keeps_pins_and_scopes_effort_rollback(self):
        board.project_settings(self.root, {'model':'gpt-6-astra','effort':'high','auto_balance':'2'})
        self.assertEqual(selection.pair(selection.main(self.root)), {'model': 'gpt-6-astra', 'effort': 'high'})
        board.project_settings(self.root, {'model':'','effort':''})
        self.assertEqual(selection.main(self.root)['effort'], 'max')
        ident=selection.key('codex','main',self.root)
        event=next(e for e in reversed(selection.read()['history']) if e['role']==ident)
        selection.rollback(event['id'])
        self.assertEqual(selection.main(self.root)['effort'], 'xhigh')
        self.assertEqual(selection.main(self.other)['effort'], 'xhigh')
        self.assertIn({'model':'gpt-6-astra','effort':'max'},selection.read()['blocked'][ident])

    def test_preview_has_seven_positions_and_does_not_change_accepted_choices(self):
        before=selection.read()
        page=board.auto_balance_fields(self.root)
        self.assertEqual(re.findall(r"data-balance='(\d)'[^>]*><p><strong>([^<]+)", page),
                         [('0', 'Intelligence +3'), ('1', 'Intelligence +2'), ('2', 'Intelligence +1'),
                          ('3', 'Balanced'), ('4', 'Economy +1'), ('5', 'Economy +2'), ('6', 'Economy +3')])
        self.assertIn("aria-valuetext='Balanced'", page)
        self.assertIn('Use Colony default',page)
        self.assertIn("href='/settings#default-intelligence'>Edit Colony default</a>", page)
        self.assertIn('adoption',page)
        self.assertEqual(selection.read(),before)
        models=board.models_page(board.registry())
        self.assertNotIn('By domain',models)
        self.assertIn('The shared Intelligence ceiling is',models)
        for value in ('-1','7','1.5','nan'):
            with self.assertRaises(KeyError):board.set_setting('auto_balance',value)

    def test_global_balance_changes_inherited_but_not_overridden_projects(self):
        board.project_settings(self.root, {'auto_balance':'0'})
        with patch.object(self.bench, 'write_helpers', wraps=self.bench.write_helpers) as write:
            board.set_setting('auto_balance','6')
        write.assert_called_once_with(self.other)
        self.assertEqual(selection.main(self.root)['effort'],'max')
        self.assertEqual(selection.main(self.other)['effort'],'high')
        self.assertEqual(selection.read()['accepted']['codex:main']['evidence']['balance'],6)

    def test_chart_highlights_the_auto_pair_at_every_stop_with_role_restrictions(self):
        from colony import intelligence, usage
        with patch.object(usage, 'scarce', return_value=['gpt-6-astra']):
            initial = selection.read()
            page = board.auto_balance_fields(self.other)
            points = [p for p in intelligence.pairs(self.bench.standings()) if p['family'] == 'codex' and p['cost']]
            panels = re.split(r"<div data-balance='\d'", page)[1:]
            self.assertEqual(len(panels), 7)
            for level, panel in enumerate(panels):
                with selection.transaction() as state:
                    state.update(copy.deepcopy(initial))
                board.set_setting('auto_balance', str(level))
                for role in ('main', *self.bench.TIERS):
                    dot = re.search(rf"<tr data-family='codex' data-role='{role}' data-pick='(\d+)'", panel)
                    choice = selection.auto('codex', role, self.other)
                    self.assertEqual(selection.pair(points[int(dot[1])]), selection.pair(choice))
            with patch.object(self.bench, 'standings', return_value=[]):
                page = board.auto_balance_fields(self.other)
                self.assertIn('graph needs a measured Intelligence Index and cost per task', page)
                self.assertNotIn("<circle", page)

    def test_saved_default_reports_launches_and_excludes_overrides_and_stopped_consoles(self):
        from colony import console
        from subprocess import CompletedProcess
        roots = [self.root, self.other]
        names = [console.session_name(r) for r in roots]
        for root, name in zip(roots, names):
            console._started(name, console.fingerprint(root), models=console.model_fingerprint(root))
        live = CompletedProcess([], 0, ''.join(n + ' 0\n' for n in names))
        original = console.subprocess.run
        def run(cmd, *args, **kwargs):
            if cmd[:3] == ['tmux', 'list-panes', '-a']:
                return live
            return original(cmd, *args, **kwargs)
        with patch.object(console.subprocess, 'run', side_effect=run):
            def status():
                return board.intelligence_status(board.registry())
            self.assertIn('2 of 2 consoles up to date', status())
            board.project_settings(self.root, {'permissions': 'plan'})
            self.assertIn('2 of 2 consoles up to date', status())
            board.set_setting('auto_balance', '6')
            self.assertIn('0 of 2 consoles up to date', status())
            self.assertIn(f'{self.other.name} · Waiting for reload', status())
            console._started(names[1], console.fingerprint(self.other))   # matching legacy launch
            self.assertIn('1 of 2 consoles up to date', status())
            board.project_settings(self.root, {'auto_balance': '2'})
            self.assertIn('1 of 1 console up to date', status())
            console._started(names[1], 'earlier-launch')
            self.assertIn('Awaiting confirmation at reload', status())
            live.stdout = names[1] + ' 1\n'
            self.assertIn('No running consoles use this default', status())

    def test_scoped_new_model_approval_is_invalidated_when_slider_changes(self):
        board.set_setting('model_adoption','ask')
        board.project_settings(self.root, {'provider':'claude'})
        with selection.transaction() as state:
            state['approved'] = [m for m in state['approved'] if m != 'claude-sonnet-5-5']
            held=state['accepted']['claude:main']
            for ident,value in list(state['accepted'].items()):
                if value['model']=='claude-sonnet-5-5':state['accepted'][ident]=copy.deepcopy(held)
        board.project_settings(self.root, {'auto_balance':'6'})
        state=selection.read()
        proposal=state['pending']['claude-sonnet-5-5']
        ident=selection.key('claude','routine',self.root)
        self.assertIn(ident,proposal['roles'])
        routine = selection.helper(self.root, 'routine')
        self.assertEqual(routine['model'], 'claude-opus-5-5')
        self.assertEqual(routine['target'], proposal['roles'][ident]['after']['evidence']['target'])
        old=proposal['id']
        board.project_settings(self.root, {'auto_balance':'5'})
        with self.assertRaisesRegex(ValueError,'changed'):
            selection.decide('claude-sonnet-5-5',old,'approve')
        self.assertEqual(selection.main(self.other)['effort'],'xhigh')


class FourthTierTest(BoardBase):
    """The person split chores in two: rote, new, keeps the value pick for mechanical work; chores, simple work
    that takes minor discernment, gets a goal like routine's. A ledger from the three tiers loses no seat."""

    def setUp(self):
        super().setUp()
        from colony import bench, intelligence
        self.bench = bench
        rows = intelligence.records(json.loads(Path(bench.__file__).with_name('data').joinpath('aa-pairs.json').read_text()))
        # Sonnet 5.5 at low, measured: the value pick, below chores' own goal (the shipped pairs lack it)
        rows += intelligence.records([dict(model='claude-sonnet-5-5', effort='low', score=35.66, cost=0.32, price=None,
                                           version='v4.3.2', date='2026-10-01', url='https://artificialanalysis.ai/models/x')])
        models = [('claude', 'claude-opus-5-5'), ('claude', 'claude-sonnet-5-5'), ('codex', 'gpt-6-astra'), ('codex', 'gpt-6.1-sol')]
        levels = ['low', 'medium', 'high', 'xhigh', 'max']
        for obj, name, value in [(bench, 'records', lambda: rows),
                                 (bench, 'lineup', lambda: [(f, m, m, levels) for f, m in models]),
                                 (providers, 'available', lambda p: [(m, m) for f, m in models if f == providers.key(p)]),
                                 (providers, 'efforts_of', lambda p, m: levels)]:
            patcher = patch.object(obj, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        board.track(self.root)
        board.project_settings(self.root, {'auto_balance': '5'})          # its own seats, beside colony's
        self.returned = {'model': 'gpt-6.1-sol', 'effort': 'low'}
        with selection.transaction() as state:
            # The ledger as the three tiers left it: no rote seat, each chores seat on the value pick, Codex's on
            # the one after Sol low, which the person returned from; no history yet.
            for ident in [i for i in state['accepted'] if ':rote' in i]:
                state['accepted'][ident.replace(':rote', ':chores')] = state['accepted'].pop(ident)
            state['accepted']['codex:chores'] = selection.concrete('codex', bench.role_pick(
                'codex', 'rote', bench.standings(), blocked=[self.returned]))
            state['blocked'] = {'codex:chores': [self.returned]}
            state['history'] = []
        self.before = selection.read()['accepted']

    def test_a_three_tier_ledger_keeps_every_seat_and_rote_starts_from_what_chores_held(self):
        self.assertFalse([i for i in self.before if ':rote' in i])
        self.assertEqual(selection.pair(self.before['codex:chores']), {'model': 'gpt-6.1-sol', 'effort': 'medium'})
        after = selection.reconcile()
        self.assertLessEqual(set(self.before), set(after['accepted']), 'no seat lost')
        chores = [i for i in self.before if i.partition(':')[2].split('@')[0] == 'chores']
        self.assertEqual(len(chores), 3, "colony's for each program, and the project's own")
        for ident in chores:
            rote = ident.replace(':chores', ':rote')
            self.assertEqual(selection.pair(after['accepted'][rote]), selection.pair(self.before[ident]),
                             f'{rote}: the value pick chores held')
        seeded = [e for e in after['history'] if ':rote' in e['role']]
        self.assertEqual([e['reason'] for e in seeded], ['Rote, the new tier, takes over the value pick chores held'] * 3,
                         'one start each, never a detour through another seat')
        self.assertEqual(after['blocked']['codex:rote'], [self.returned], 'what the person returned from stays returned from')
        self.assertEqual(selection.pair(selection.auto('codex', 'rote')), selection.pair(self.before['codex:chores']))
        self.assertEqual(selection.pair(after['accepted']['claude:chores']), {'model': 'claude-opus-5-5', 'effort': 'medium'},
                         'chores moves to its own goal, by the adoption policy')
        self.assertNotEqual(selection.pair(self.before['claude:chores']), selection.pair(after['accepted']['claude:chores']))
        self.assertEqual(selection.reconcile()['history'], after['history'], 'once: a second look changes nothing')
        self.bench.write_helpers(self.root)
        agents = self.root / '.claude' / 'agents'
        for tier, name in (('rote', 'colony-rote'), ('chores', 'colony-chores')):
            seat = selection.helper(self.root, tier)
            self.assertIn(f"model: {seat['model']}\neffort: {seat['effort']}\n", (agents / f'{name}.md').read_text())

    def test_every_place_the_tiers_are_shown_has_all_four(self):
        import argparse
        import contextlib
        import html
        import io
        from colony import cli
        selection.reconcile()
        self.assertEqual(list(self.bench.effective(self.root)), ['routine', 'step-up', 'chores', 'rote'])
        fields = board.tier_fields(self.root)
        for tier in ('routine', 'step-up', 'chores', 'rote'):
            self.assertIn(f"name='tier_{tier}'", fields, 'a project can pin each tier')
            self.assertIn(f"name='helper_claude:{tier}'", board.global_role_fields(), "and colony's Settings each")
        models = html.unescape(board.models_page(board.registry()))
        for family in ('claude', 'codex'):
            for role in ('chores', 'rote'):
                self.assertIn(f'{family} · {role}', models)
        self.assertIn('Rote keeps its value pick at every position', board.auto_balance_fields(self.root))
        out = io.StringIO()
        with patch.object(board, 'root_of', return_value=self.root), contextlib.redirect_stdout(out):
            cli.cmd_models(argparse.Namespace(what=None, args=[], why=None))
        self.assertEqual([line.split()[0] for line in out.getvalue().splitlines()[:4]], ['routine', 'step-up', 'chores', 'rote'])
        self.assertIn('Helpers run at four tiers (routine, step-up, chores, rote)', ' '.join((board.GUIDES / 'helpers.md').read_text().split()))

    def test_models_rejects_an_unavailable_pair_and_can_reset_an_old_one(self):
        import argparse
        import contextlib
        import io
        from colony import cli

        def models(what=None, *args):
            out, errors = io.StringIO(), io.StringIO()
            with patch.object(board, 'root_of', return_value=self.root), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(errors):
                status = cli.cmd_models(argparse.Namespace(what=what, args=list(args), why=None))
            return status, out.getvalue(), errors.getvalue()

        selection.reconcile()
        for model, effort in (('gpt-6.1-sol', 'low'), ('claude-opus-5-5', 'ultra')):
            with self.subTest(model=model, effort=effort):
                status, _, errors = models('set', 'chores', model, effort)
                self.assertEqual(status, 2)
                self.assertIn('Claude Code', errors)
                self.assertIn(model, errors)
                self.assertNotIn('chores', self.bench.plan(self.root))

        self.bench.set_plan(self.root, 'chores', 'gpt-6.1-sol', 'low')
        status, out, errors = models()
        self.assertEqual(status, 2)
        self.assertIn('chores', errors)
        self.assertIn('gpt-6.1-sol', errors)
        self.assertIn('routine', out)
        self.assertIn('rote', out)
        self.assertEqual(models('reset', 'chores')[0], 0)
        self.assertEqual(models()[0], 0)

    def test_turbo_leaves_rote_and_chores_unboosted(self):
        from colony import turbo
        selection.reconcile()
        entries = self.bench.standings()
        up = turbo.picks(self.root)
        self.assertIn('main', up, 'turbo raises this project two positions toward Intelligence')
        self.assertLessEqual(set(up), {'main', 'routine'})
        held = selection.read()['accepted'][selection.key('claude', 'chores', self.root)]
        raised = selection.recommended('claude', 'chores', turbo.raised(5), selection.pools(selection.read(), entries), ())
        self.assertNotEqual(selection.pair(raised), selection.pair(held), 'raised, chores would have moved; it stays')
