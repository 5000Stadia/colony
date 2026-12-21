import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from colony import bench, board, catalog_freshness, monitor, providers


class CatalogFreshnessTest(unittest.TestCase):
    def test_codex_shows_identity_and_flags_an_older_client(self):
        p=providers.get('codex')
        metadata=dict(client_version='0.159.3',fetched_at='2026-10-01T12:00:00Z',identity='fixture-account')
        with patch.object(p,'catalog_snapshot',return_value=([],metadata)),patch.object(p,'version',return_value='codex-cli 0.160.0'):
            result=catalog_freshness.info(p)
        self.assertIn(('Identity','fixture-account'),result['fields'])
        self.assertIn(('Fetched','2026-10-01 12:00 UTC'),result['fields'])
        self.assertEqual(result['warnings'],['Catalog predates the installed Codex version'])

    def test_claude_flags_expiry_and_installation_then_reads_a_refreshed_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);folder=root/'cache'/'model-catalog';folder.mkdir(parents=True)
            path=folder/'fixture-cc.json'
            program=root/'claude';program.write_text('fixture');os.utime(program,(2000,2000))
            def write(fetched,stale):
                path.write_text(json.dumps(dict(fetchedAt=fetched,staleAt=stale,catalog={'config':{'models':[]}})))
            write(1000,3000)
            p=providers.get('claude')
            with patch.object(p,'config_home',return_value=root),patch.object(catalog_freshness.shutil,'which',return_value=str(program)):
                result=catalog_freshness.info(p,now=4000)
                self.assertEqual(len(result['warnings']),2)
                write(4000,5000)
                self.assertFalse(catalog_freshness.info(p,now=4000)['warnings'])
            self.assertEqual(catalog_freshness.display_time(1790856000000), '2026-10-01 12:00 UTC')


from tests.test_board import BoardBase


class CatalogStartupTest(BoardBase):
    def test_session_start_reads_new_native_catalog_without_model_calls(self):
        from colony import board
        board.track(self.root)
        config=Path(self.tmp.name)/'claude-config'
        folder=config/'cache'/'model-catalog';folder.mkdir(parents=True)
        path=folder/'fixture-cc.json'
        path.write_text(json.dumps(dict(fetchedAt=1790856000000,staleAt=1790859600000,
                                       catalog={'config':{'models':[{'id':'claude-fixture','section':'main',
                                               'thinking':{'effort_options':[{'id':'high'}]}}]}})))
        with patch.dict(os.environ,CLAUDE_CONFIG_DIR=str(config)):
            result=self.cli('notes','--deliver','--session')
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(providers.available(providers.get('claude')),[('claude-fixture','Fixture')])
        with patch.object(catalog_freshness,'info',return_value={'fields':[('Identity','fixture-account')],
                                                              'warnings':['Catalog predates the installed Codex version']}):
            page=board.settings_page(board.registry())
        self.assertIn('Identity: fixture-account',page)
        self.assertIn('Catalog predates the installed Codex version',page)
        self.assertIn('next session start',page)


class WatcherModelsTest(BoardBase):
    def test_a_hung_version_probe_leaves_the_watcher_free(self):
        watcher = monitor.Watcher()
        watcher.versions_read = 0
        entered, released, returned, finished = (threading.Event() for _ in range(4))
        provider = providers.get("claude")

        def hung_version():
            entered.set()
            released.wait(5)
            finished.set()
            return "1.0"

        def check_models():
            watcher.models()
            returned.set()

        with patch.object(providers, "usable", side_effect=lambda p: p is provider), \
                patch.object(provider, "version", side_effect=hung_version) as version, \
                patch.object(providers, "discover", return_value=[]), patch.object(bench, "lineup", return_value=[]):
            caller = threading.Thread(target=check_models)
            caller.start()
            try:
                self.assertTrue(entered.wait(2), "the scheduled probe started")
                self.assertTrue(returned.wait(1), "the watcher returned while the CLI stayed hung")
                watcher.versions_read = 0
                watcher.models()
                self.assertEqual(version.call_count, 1, "ticks do not pile up more probes while it runs")
            finally:
                released.set()
                caller.join(5)
                self.assertTrue(finished.wait(2))
                worker = getattr(watcher, "models_worker", None)
                if worker:
                    worker.join(5)

    def test_new_model_gets_one_fetch_after_the_hourly_cooldown(self):
        watcher = monitor.Watcher()
        path = board.home() / "bench" / "lineup.json"
        board.save_json(path, ["old"])   # the ledger format users already have
        lineup = [("claude", "old", "Old", [])]
        since = 0.5 / 24
        with patch.object(providers, "usable", return_value=False), patch.object(providers, "discover"), \
                patch.object(bench, "lineup", return_value=lineup), patch.object(bench, "name", side_effect=str), \
                patch.object(bench, "aa_key", return_value="fixture"), \
                patch.object(bench, "days_since_fetch", side_effect=lambda: since), \
                patch.object(bench, "refresh") as refresh, patch.object(board, "notice") as notice, \
                patch("colony.selection.reconcile"), patch.object(board, "rewire_projects"):
            watcher.models_daily()
            lineup.append(("claude", "new", "New", []))
            watcher.models_daily()
            refresh.assert_not_called()
            notice.assert_called_once()
            since = 2 / 24
            monitor.Watcher().models_poll()    # the deferred fetch survives a restart and needs no new upgrade
            refresh.assert_called_once()
            monitor.Watcher().models_daily()
            refresh.assert_called_once()
            notice.assert_called_once()

    def test_graph_arrivals_wait_for_a_point_and_stay_dismissed_across_restarts(self):
        from colony import inbox
        entries = [{"pair": {"model": "old", "cost": 1}}]
        lineup = [("claude", "old", "Old", [])]
        with patch.object(providers, "discover", return_value=[]), patch.object(bench, "aa_key", return_value=None), \
                patch.object(bench, "lineup", return_value=lineup), patch.object(bench, "name", return_value="Test & Co"), \
                patch.object(bench, "standings", return_value=entries), patch("colony.selection.reconcile"), \
                patch.object(board, "rewire_projects"), patch.object(board, "model_changes", return_value=""):
            def poll():
                monitor.Watcher().models_refresh({})
            poll()
            self.assertEqual(board.notices(), [], "no announcements for the existing graph")
            lineup.append(("codex", "test/new", "Test & Co", ["high", "max"]))
            entries.append({"pair": {"model": "test/new", "cost": None}})
            poll()
            self.assertEqual(board.own_rows(), 0, "discovery alone does not add an Inbox entry")
            [pending] = board.notices()
            self.assertEqual(pending["kind"], "lineup")
            entries[-1]["pair"]["cost"] = 1
            entries.append({"pair": {"model": "test/new", "cost": 2}})
            poll()
            poll()
            [notice] = board.notices()  # also clears the obsolete waiting banner
            self.assertEqual(notice["graph_model"], "test/new")
            self.assertEqual(board.own_rows(), 1)
            page = inbox.html(board.registry(), part="colony")
            self.assertIn("Test &amp; Co is now on the intelligence graph.", page)
            self.assertIn("href='/usage?model=test%2Fnew#intelligence'", page)
            self.assertNotIn("View graph", inbox.html(board.registry(), part="needs"))
            self.assertNotIn("View graph", board.notices_html())
            board.dismiss_notice(notice["id"])
            missing = entries.pop()
            entries.pop()
            poll()
            entries.append(missing)
            poll()
            self.assertEqual(board.own_rows(), 0)

    def test_new_model_already_measured_gets_only_one_graph_notice_on_upgrade(self):
        board.save_json(board.home() / "bench" / "lineup.json", ["old"])
        lineup = [("claude", mid, mid, []) for mid in ("old", "new")]
        entries = [{"pair": {"model": mid, "cost": 1}} for _, mid, _, _ in lineup]
        with patch.object(providers, "discover", return_value=[]), patch.object(bench, "aa_key", return_value=None), \
                patch.object(bench, "lineup", return_value=lineup), patch.object(bench, "standings", return_value=entries), \
                patch("colony.selection.reconcile"), patch.object(board, "rewire_projects"):
            monitor.Watcher().models_refresh({})
            [notice] = board.notices()
            self.assertEqual(notice["graph_model"], "new")

    def test_startup_version_is_the_baseline_for_the_first_scheduled_probe(self):
        self._check_model_poll(catalog_changes=False)

    def test_a_late_catalog_is_picked_up_without_another_binary_upgrade(self):
        self._check_model_poll(catalog_changes=True)

    def _check_model_poll(self, catalog_changes):
        watcher = monitor.Watcher()
        board.set_setting("auto_update", "off")
        provider = providers.get("claude")
        config = Path(self.tmp.name) / "claude-config"
        folder = config / "cache" / "model-catalog"
        folder.mkdir(parents=True)
        path = folder / "fixture-cc.json"

        def write_catalog(*models):
            path.write_text(json.dumps({"catalog": {"config": {"models": [{"id": m} for m in models]}}}))

        class InlineThread:
            def __init__(self, target, daemon):
                self.target = target

            def start(self):
                self.target()

            def is_alive(self):
                return False

        write_catalog("claude-old")
        startup = 100000
        watcher.discovered = 0
        now, version = startup, "1.0"
        with patch.object(monitor.threading, "Thread", InlineThread), patch.object(monitor.time, "time", side_effect=lambda: now), \
                patch.object(providers, "usable", side_effect=lambda p: p is provider), \
                patch.object(provider, "config_home", return_value=config), \
                patch.object(provider, "version", side_effect=lambda: version), patch.object(bench, "aa_key", return_value=None), \
                patch("colony.selection.reconcile") as reconcile, patch.object(board, "rewire_projects"), \
                patch.object(board, "notice"):
            watcher.models()
            self.assertIn("claude-old", dict(providers.available(provider)))
            if catalog_changes:
                now = startup + 900
                watcher.models()     # establish a version baseline even on the old implementation
                now = startup + 1800
                version = "2.0"
                watcher.models()     # the binary changed, but its on-disk menu is still the old one
                self.assertIn("claude-old", dict(providers.available(provider)))
                write_catalog("claude-old", "claude-new")
                now = startup + 2700
                watcher.models()
                self.assertIn("claude-new", dict(providers.available(provider)))
            else:
                now = startup + 900
                version = "2.0"
                watcher.models()
                self.assertEqual(reconcile.call_count, 2, "the first scheduled probe detected the upgrade")
