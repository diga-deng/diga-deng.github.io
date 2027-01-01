"""Isolated activation tests. No credentials, real network or service manager."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest import TestCase
from unittest.mock import call, patch
import uuid

import activate_counter as cut
import reconcile
import storage


class ReconcileExport(TestCase):
    def test_real_worker_replay_and_stale_export(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(storage, 'DB', Path(tmp) / 'views.db'):
            storage.init()
            place = ['XX', '', '', None, None]
            storage.record(str(uuid.uuid4()), '127.0.0.1', place)
            def invoke(n, expect=None, public=None):
                doc = [dict(day='2026-12-30', place=json.dumps(place), country='XX',
                            region='', city='', lat=None, lon=None, views=n)]
                expected = expect or reconcile.describe(storage.parse_history(doc))['sha256']
                def local(*cmd, data, timeout):
                    self.assertEqual(cmd[:5], ('/usr/bin/sudo', '-n', '-u', 'diga-map', '--'))
                    self.assertNotIn('2026-12-30', ' '.join(map(str, cmd)))
                    proc = subprocess.run([sys.executable, *cmd[6:]], input=data, timeout=timeout,
                                          capture_output=True, env=dict(ATLAS_DB=str(storage.DB)))
                    if proc.returncode:
                        raise cut.Stop('Local check rejected input')
                    return proc.stdout
                with patch.object(cut, 'run', local), patch.object(cut, 'CODE', Path(__file__).resolve().parent):
                    return cut.reconcile(json.dumps(doc).encode(), expected, public)
            with self.assertRaises(cut.Stop):
                invoke(10, 'a' * 64)
            self.assertFalse(list(Path(tmp).glob('before-sync-*.sqlite')))
            self.assertEqual(invoke(10)['totalViews'], 11)
            backup, = Path(tmp).glob('before-sync-*.sqlite')
            self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
            with storage.connection(backup) as db:
                self.assertEqual(db.execute('SELECT sum(views) FROM daily').fetchone(), (1,))
            self.assertEqual(invoke(10)['totalViews'], 11)
            self.assertEqual(invoke(11)['totalViews'], 12)
            with self.assertRaises(cut.Stop):
                invoke(10)
            self.assertEqual(invoke(11, public=json.dumps(storage.statistics()))['currentViews'], 1)
            with self.assertRaises(cut.Stop):
                invoke(11, public='{}')


class Activation(TestCase):
    def setUp(self):
        ctx = ExitStack()
        self.addCleanup(ctx.close)
        self.drop = Path(ctx.enter_context(tempfile.TemporaryDirectory())) / 'map.d' / '50-collection.conf'
        ctx.enter_context(patch.object(cut, 'DROP', self.drop))
        for name in ('installed', 'identity', 'check', 'reconcile', 'readback', 'trusted', 'run', 'admin'):
            setattr(self, name, ctx.enter_context(patch.object(cut, name)))
        self.installed.side_effect = self.drop.exists
        self.identity.side_effect = lambda unit: 'same-' + unit
        def fake_admin(cmd, *opts):
            if cmd == '/usr/bin/mkdir':
                self.drop.parent.mkdir()
            elif cmd == '/usr/bin/install':
                shutil.copyfile(opts[-2], opts[-1])
            elif cmd == '/usr/bin/unlink':
                self.drop.unlink()
            else:
                self.assertEqual(cmd, cut.CTL)
                self.assertIn(opts, [('daemon-reload',), ('restart', cut.MAP)])
        self.admin.side_effect = fake_admin

    def perform(self):
        return cut.activate(b'private fixture', '0' * 64)

    def test_success_and_resync_without_service_changes(self):
        self.perform()
        self.assertEqual(self.drop.read_bytes(), cut.CONTENT)
        self.assertEqual(self.check.call_args_list, [call(False), call(True)])
        self.admin.reset_mock()
        self.perform()
        self.admin.assert_not_called()
        self.assertEqual(self.reconcile.call_count, 2)

    def test_failed_readback_restores_readonly(self):
        self.readback.side_effect = [{'totalViews': 1}, cut.Stop('bad readback')]
        with self.assertRaisesRegex(cut.Stop, 'bad readback'):
            self.perform()
        self.assertFalse(self.drop.exists())
        self.assertEqual(self.check.call_args_list, [call(False), call(True), call(False)])

    def test_no_changes_if_initial_checks_fail(self):
        self.check.side_effect = cut.Stop('bad HTTPS')
        with self.assertRaises(cut.Stop):
            self.perform()
        self.reconcile.assert_not_called()
        self.admin.assert_not_called()

    def test_probe_is_loopback_tls_and_never_a_valid_event(self):
        self.run.return_value = b'\n400|https://diga-deng.github.io'
        self.assertEqual(cut.request('/api/visit', 'POST')[:2], (400, cut.ORIGIN))
        args = self.run.call_args.args
        self.assertIn(cut.HOST + ':443:127.0.0.1', args)
        self.assertIn('Origin: ' + cut.ORIGIN, args)
        self.assertEqual(args[args.index('--data-binary') + 1], '{}')
        self.assertNotIn('-k', args)
