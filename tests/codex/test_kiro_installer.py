"""Kiro installer ownership, shell rendering, and global CLI boundaries."""
import importlib.util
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
        self.installer.install_permission_profile = True
        with patch.object(self.installer, 'install_vendor') as vendor, \
                patch.object(self.installer, 'install_mcp'), \
                patch.object(self.installer, 'set_default_agent'):
            with self.assertRaisesRegex(kiro.InstallConflict, 'arquivo sem dono'):
                self.installer.install()
        vendor.assert_not_called()
        self.assertEqual('# Local policy\nrules:\n', permissions.read_text(encoding='utf-8'))
        self.assertFalse(self.installer.manifest_path.exists())

    def test_permission_profile_requires_opt_in_and_remains_owned_when_flag_is_omitted(self):
        permissions = self.kiro_home / 'settings/permissions.yaml'
        self.installer.install()
        self.assertFalse(permissions.exists())

        permissions.parent.mkdir(parents=True)
        permissions.write_text('rules: []\n', encoding='utf-8')
        self.installer.install()
        self.assertEqual('rules: []\n', permissions.read_text(encoding='utf-8'))
        permissions.unlink()

        self.installer.install_permission_profile = True
        self.installer.install()
        installed = permissions.read_bytes()
        digest = self.installer.load_manifest()['files'][str(permissions)]
        self.installer.install_permission_profile = False
        self.installer.install()
        self.assertEqual(installed, permissions.read_bytes())
        self.assertEqual(digest, self.installer.load_manifest()['files'][str(permissions)])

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

    def test_global_permission_opt_in_refuses_user_selected_default_agent(self):
        with patch.object(kiro.Path, 'home', return_value=self.kiro_home.parent):
            installer = kiro.Installer(ROOT, ROOT / 'harness/kiro', self.kiro_home.parent / '.kiro', True)
            installer.install_permission_profile = True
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
        with patch.object(kiro.Path, 'home', return_value=self.kiro_home.parent):
            installer = kiro.Installer(ROOT, ROOT / 'harness/kiro', self.kiro_home.parent / '.kiro', True)
            with patch.object(installer, 'install_vendor') as vendor, \
                    patch.object(installer, 'install_mcp') as mcp, \
                    patch.object(installer, 'set_default_agent') as default:
                installer.install()
        vendor.assert_called_once()
        mcp.assert_called_once()
        default.assert_called_once()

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
