"""Kiro installer ownership, shell rendering, and global CLI boundaries."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import shlex
from subprocess import CompletedProcess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('kiro_installer', ROOT / 'installers/kiro/install.py')
kiro = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kiro)


class KiroInstallerTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.kiro_home = Path(temp.name).resolve() / "Kiro User's Home"
        self.installer = kiro.Installer(ROOT, ROOT / 'harness/kiro', self.kiro_home, integrations=False)

    def test_unowned_permissions_are_preserved_before_any_vendor_changes(self):
        permissions = self.kiro_home / 'settings/permissions.yaml'
        permissions.parent.mkdir(parents=True)
        permissions.write_text('# Local policy\nrules:\n', encoding='utf-8')
        self.installer.integrations = True
        with patch.object(self.installer, 'install_vendor') as vendor, \
                patch.object(self.installer, 'install_mcp'), \
                patch.object(self.installer, 'set_default_agent'):
            with self.assertRaisesRegex(kiro.InstallConflict, 'arquivo sem dono.*--skip-permission-profile'):
                self.installer.install()
        vendor.assert_not_called()
        self.assertEqual('# Local policy\nrules:\n', permissions.read_text(encoding='utf-8'))
        self.assertFalse(self.installer.manifest_path.exists())

    def adapter_profile(self):
        return (ROOT / 'harness/kiro/permissions.yaml').read_text(encoding='utf-8')

    def run_main(self, *flags):
        argv = ['install.py', '--skip-integrations', '--kiro-home', str(self.kiro_home), *flags]
        stdout = io.StringIO()
        with patch.object(kiro.sys, 'argv', argv), \
                patch.object(kiro.subprocess, 'run', side_effect=AssertionError('global CLI invoked')), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            return kiro.main(), stdout.getvalue()

    def test_default_install_writes_adapter_profile_and_records_it_in_manifest(self):
        permissions = self.kiro_home / 'settings/permissions.yaml'
        self.installer.install()
        self.assertEqual(self.adapter_profile(), permissions.read_text(encoding='utf-8'))
        expected = kiro.sha(self.adapter_profile().encode('utf-8'))
        self.assertEqual(expected, self.installer.load_manifest()['files'][str(permissions)])

    def test_default_check_fails_when_profile_is_missing_or_divergent(self):
        permissions = self.kiro_home / 'settings/permissions.yaml'
        self.installer.install()
        self.assertNotEqual('FALHA', self.installer.validate()[0])
        for state, mutate in (('missing', permissions.unlink),
                              ('divergent', lambda: permissions.write_text('rules: []\n', encoding='utf-8'))):
            with self.subTest(state=state):
                mutate()
                lines = self.installer.validate()
                self.assertEqual('FALHA', lines[0])
                self.assertIn(f'divergente: {permissions}', lines)

    def test_skip_permission_profile_neither_writes_nor_checks_profile(self):
        permissions = self.kiro_home / 'settings/permissions.yaml'
        installer = kiro.Installer(ROOT, ROOT / 'harness/kiro', self.kiro_home, integrations=False,
                                   install_permission_profile=False)
        installer.install()
        self.assertFalse(permissions.exists())
        self.assertNotIn(str(permissions), installer.load_manifest()['files'])
        self.assertNotEqual('FALHA', installer.validate()[0])

    def test_skip_permission_profile_preserves_user_file_and_owned_profile(self):
        permissions = self.kiro_home / 'settings/permissions.yaml'
        skipping = kiro.Installer(ROOT, ROOT / 'harness/kiro', self.kiro_home, integrations=False,
                                  install_permission_profile=False)
        permissions.parent.mkdir(parents=True)
        permissions.write_text('rules: []\n', encoding='utf-8')
        skipping.install()
        self.assertEqual('rules: []\n', permissions.read_text(encoding='utf-8'))
        permissions.unlink()

        self.installer.install()
        installed = permissions.read_bytes()
        digest = self.installer.load_manifest()['files'][str(permissions)]
        skipping.install()
        self.assertEqual(installed, permissions.read_bytes())
        self.assertEqual(digest, skipping.load_manifest()['files'][str(permissions)])

    def test_cli_installs_profile_by_default_and_honors_skip_flag(self):
        permissions = self.kiro_home / 'settings/permissions.yaml'
        self.assertEqual(0, self.run_main('--skip-permission-profile')[0])
        self.assertFalse(permissions.exists())
        self.assertEqual(0, self.run_main('--skip-permission-profile', '--check')[0])
        self.assertEqual(1, self.run_main('--check')[0])
        self.assertEqual(0, self.run_main()[0])
        self.assertEqual(self.adapter_profile(), permissions.read_text(encoding='utf-8'))
        self.assertEqual(0, self.run_main('--check')[0])

    def test_cli_still_accepts_deprecated_install_permission_profile_flag(self):
        permissions = self.kiro_home / 'settings/permissions.yaml'
        self.assertEqual(0, self.run_main('--install-permission-profile')[0])
        self.assertEqual(self.adapter_profile(), permissions.read_text(encoding='utf-8'))
        self.assertEqual(0, self.run_main('--install-permission-profile', '--check')[0])

    def test_cli_rejects_install_and_skip_permission_flags_together(self):
        with self.assertRaises(SystemExit) as exit_:
            self.run_main('--install-permission-profile', '--skip-permission-profile')
        self.assertEqual(2, exit_.exception.code)
        self.assertFalse(self.installer.manifest_path.exists())

    def test_global_install_and_check_refuse_divergent_kiro_home_environment(self):
        with patch.object(kiro.Path, 'home', return_value=self.kiro_home.parent):
            installer = kiro.Installer(ROOT, ROOT / 'harness/kiro', self.kiro_home.parent / '.kiro', False)
            with patch.dict(kiro.os.environ, {'KIRO_HOME': str(self.kiro_home)}), \
                    patch.object(kiro.subprocess, 'run', side_effect=AssertionError('unexpected CLI call')):
                for operation in (installer.install, installer.validate):
                    with self.subTest(operation=operation.__name__):
                        with self.assertRaisesRegex(kiro.InstallConflict, 'KIRO_HOME'):
                            operation()
        self.assertFalse(installer.manifest_path.exists())

    def test_global_default_install_refuses_user_selected_default_agent(self):
        with patch.object(kiro.Path, 'home', return_value=self.kiro_home.parent):
            installer = kiro.Installer(ROOT, ROOT / 'harness/kiro', self.kiro_home.parent / '.kiro', True)
            response = CompletedProcess([], 0, stdout='custom-agent (global)\n', stderr='')
            with patch.object(kiro.subprocess, 'run', return_value=response) as cli, \
                    patch.object(installer, 'install_vendor') as vendor:
                with self.assertRaisesRegex(kiro.InstallConflict, 'custom-agent'):
                    installer.install()
        self.assertEqual(1, cli.call_count)
        vendor.assert_not_called()
        self.assertFalse(installer.manifest_path.exists())

    def test_rendered_hooks_parse_paths_with_spaces_and_apostrophes(self):
        files, _ = self.installer.desired()
        hooks = json.loads(files[self.kiro_home / 'hooks/oh-my-harness.json'])['hooks']
        wrapper = str(self.kiro_home / 'omh/hooks/kiro-hook.sh')
        self.assertEqual(
            [[wrapper, 'kb-pointer'], [wrapper, 'kb-write-guard'], [wrapper, 'quality-gate']],
            [shlex.split(hook['action']['command']) for hook in hooks],
        )

    def test_alternate_home_install_and_check_do_not_call_global_cli(self):
        self.installer.integrations = True
        with patch.object(self.installer, 'install_vendor') as vendor, \
                patch.object(kiro.subprocess, 'run', side_effect=AssertionError('global CLI invoked')):
            self.installer.install()
            self.assertNotEqual('FALHA', self.installer.validate()[0])
        vendor.assert_called_once()
        self.assertTrue(self.installer.manifest_path.is_file())

    def test_standard_home_keeps_global_integration(self):
        for install_profile, default_kwargs in ((True, {'require_harness': True}), (False, {})):
            user_home = self.kiro_home.parent / f'user-{install_profile}'
            with self.subTest(install_permission_profile=install_profile), \
                    patch.object(kiro.Path, 'home', return_value=user_home):
                installer = kiro.Installer(ROOT, ROOT / 'harness/kiro', user_home / '.kiro', True,
                                           install_permission_profile=install_profile)
                with patch.object(installer, 'install_vendor') as vendor, \
                        patch.object(installer, 'install_mcp') as mcp, \
                        patch.object(installer, 'configured_default_agent', return_value=kiro.DEFAULT_AGENT), \
                        patch.object(installer, 'set_default_agent') as default:
                    installer.install()
                vendor.assert_called_once()
                mcp.assert_called_once()
                default.assert_called_once_with(**default_kwargs)
                permissions = installer.home / 'settings/permissions.yaml'
                self.assertEqual(install_profile, permissions.is_file())

    def test_modified_managed_symlink_is_preserved(self):
        with patch.object(self.installer, 'set_default_agent'):
            self.installer.install()
            link = self.kiro_home / 'omh/source'
            link.unlink()
            user_target = self.kiro_home / 'user-source'
            link.symlink_to(user_target)
            with self.assertRaises(kiro.InstallConflict):
                self.installer.install()
        self.assertEqual(user_target, link.readlink())

    def test_managed_directory_cannot_redirect_writes_outside_root(self):
        outside = self.kiro_home.parent / 'outside'
        outside.mkdir()
        self.kiro_home.mkdir()
        (self.kiro_home / 'agents').symlink_to(outside, target_is_directory=True)
        with patch.object(self.installer, 'set_default_agent'):
            with self.assertRaises(kiro.InstallConflict):
                self.installer.install()
        self.assertEqual([], list(outside.iterdir()))
