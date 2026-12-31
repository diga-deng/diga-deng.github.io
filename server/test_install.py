"""Exercise sudo handling without requesting any host privileges."""
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch, call
import install_counter as deploy


class InstallationPolicy(TestCase):
    def test_direct_command_not_timestamp_validation(self):
        def mixed(*cmd):
            if '-v' in cmd:
                raise RuntimeError('a password is required')
            return ''
        with patch.object(deploy, 'call', side_effect=mixed) as actions:
            deploy.check_access()
            actions.assert_called_once_with('/usr/bin/sudo', '-n', '/usr/bin/true')

    def test_unavailable_sudo_stops_at_probe(self):
        with patch.object(deploy, 'call', side_effect=RuntimeError('a password is required')) as steps:
            with self.assertRaisesRegex(RuntimeError, 'SUDO CHECK FAILED before installation'):
                deploy.check_access()
            self.assertEqual(steps.call_args_list, [call('/usr/bin/sudo', '-n', '/usr/bin/true')])

    def test_rejected_late_permission_causes_no_writes(self):
        def deny_enable(*cmd):
            self.assertEqual(cmd[:4], ('/usr/bin/sudo', '-n', '-l', '--'))
            if 'enable' in cmd:
                raise RuntimeError('not allowed')
            return ''
        with patch.object(deploy, 'guard'), patch.object(deploy, 'admin') as writes, \
                patch.object(deploy, 'call', side_effect=deny_enable):
            with self.assertRaisesRegex(RuntimeError, 'SUDO POLICY CHECK FAILED before installation'):
                deploy.install(Path('/unused'), {}, None)
            writes.assert_not_called()
