"""Kiro installer resolves permission-profile and default-agent conflicts instead of failing.

Kiro CLI V3 checks every sub-agent call against the parent session policy
(https://kiro.dev/docs/custom-agents/subagents/), so the default install keeps the profile and
moves a user profile to ~/.kiro/omh/local/permissions.yaml, whose rules are appended.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from subprocess import CompletedProcess
import tempfile
import unittest
from unittest.mock import patch

try:
    import yaml
except ImportError:  # pragma: no cover - the project gate runs with pyyaml
    yaml = None

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('kiro_installer_profile', ROOT / 'installers/kiro/install.py')
kiro = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kiro)

ADAPTER = (ROOT / 'harness/kiro/permissions.yaml').read_text(encoding='utf-8')
USER_RULE = {'capability': 'shell', 'match': ['curl *'], 'effect': 'deny'}
USER_PROFILE = '# Minha política\nrules:\n  - capability: shell\n    match: ["curl *"]\n    effect: deny\n'


class FakeKiroCli:
    """Holds chat.defaultAgent like `kiro-cli settings`; any other command is unexpected."""

    def __init__(self, default: str | None, accepts_writes: bool = True) -> None:
        self.default, self.accepts_writes, self.writes = default, accepts_writes, []

    def __call__(self, argv, **_):
        if argv[:3] != ['kiro-cli', 'settings', 'chat.defaultAgent']:
            raise AssertionError(f'unexpected CLI call: {argv}')
        if len(argv) == 4:
            self.writes.append(argv[3])
            if self.accepts_writes:
                self.default = argv[3]
            return CompletedProcess(argv, 0, '', '')
        if self.default is None:
            return CompletedProcess(argv, 1, '', 'error: No value associated with chat.defaultAgent')
        return CompletedProcess(argv, 0, f'"{self.default}" (global)\n', '')


@unittest.skipUnless(yaml, 'pyyaml is required to parse the generated permission profile')
class PermissionProfileMergeTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve() / 'kiro-home'
        self.installer = kiro.Installer(ROOT, ROOT / 'harness/kiro', self.home, integrations=False)
        self.profile = self.home / 'settings/permissions.yaml'
        self.local_profile = self.home / 'omh/local/permissions.yaml'
        self.adapter_rules = yaml.safe_load(ADAPTER)['rules']

    def write(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def installed(self) -> dict:
        return yaml.safe_load(self.profile.read_text(encoding='utf-8'))

    def assert_owned_and_checked(self):
        digest = self.installer.load_manifest()['files'][str(self.profile)]
        self.assertEqual(kiro.sha(self.profile.read_bytes()), digest)
        self.assertNotEqual('FALHA', self.installer.validate()[0])

    def test_unowned_profile_moves_to_backup_and_local_and_its_rules_are_appended(self):
        self.write(self.profile, USER_PROFILE)
        log = self.installer.install()
        self.assertEqual(USER_PROFILE, self.local_profile.read_text(encoding='utf-8'))
        backup = self.installer.backup / 'settings/permissions.yaml'
        self.assertEqual(USER_PROFILE, backup.read_text(encoding='utf-8'))
        self.assertTrue(self.profile.read_text(encoding='utf-8').startswith(ADAPTER))
        self.assertEqual(self.adapter_rules + [USER_RULE], self.installed()['rules'])
        self.assert_owned_and_checked()
        for expected in (f'backup: {self.profile}', f'local criado: {self.local_profile}', 'regras fundidas: 1 regra(s)'):
            self.assertTrue(any(line.startswith(expected) for line in log), f'{expected!r} ausente em {log}')

    def test_modified_managed_profile_keeps_user_edits_through_local(self):
        self.installer.install()
        edited = self.profile.read_text(encoding='utf-8') + '  - capability: web_fetch\n    effect: deny\n'
        self.profile.write_text(edited, encoding='utf-8')
        self.installer.install()
        self.assertEqual(edited, self.local_profile.read_text(encoding='utf-8'))
        self.assertIn({'capability': 'web_fetch', 'effect': 'deny'}, self.installed()['rules'])
        self.assertEqual(self.adapter_rules, self.installed()['rules'][:len(self.adapter_rules)])
        self.assert_owned_and_checked()

    def test_existing_local_profile_is_kept_and_the_user_file_only_goes_to_backup(self):
        local = 'rules:\n  - capability: web_search\n    effect: ask\n'
        self.write(self.local_profile, local)
        self.write(self.profile, USER_PROFILE)
        log = self.installer.install()
        self.assertEqual(local, self.local_profile.read_text(encoding='utf-8'))
        backup = self.installer.backup / 'settings/permissions.yaml'
        self.assertEqual(USER_PROFILE, backup.read_text(encoding='utf-8'))
        self.assertEqual(self.adapter_rules + [{'capability': 'web_search', 'effect': 'ask'}],
                         self.installed()['rules'])
        self.assertTrue(any(line.startswith(f'local mantido: {self.local_profile}') for line in log), log)
        self.assert_owned_and_checked()

    def test_supported_local_layouts_merge_into_valid_yaml(self):
        cases = {
            'column-zero items': ('rules:\n- capability: shell\n  match: ["curl *"]\n  effect: deny\n', [USER_RULE], None),
            'deep indentation': ('rules:\n    # comentário\n    - capability: shell\n      match:\n'
                                 '        - "curl *"\n      effect: deny\n', [USER_RULE], None),
            'document marker and CRLF': ('---\r\nrules:\r\n  - {capability: shell, match: ["curl *"], effect: deny}\r\n',
                                         [USER_RULE], None),
            'empty rules': ('rules: []\n', [], None),
            'comment after key': ('rules: # minhas regras\n  - capability: shell\n    match: ["curl *"]\n'
                                  '    effect: deny\n', [USER_RULE], None),
            'empty rules with comment': ('rules: [] # nada\n', [], None),
            'policies only': ('policies:\n  - read-all\n', [], ['read-all']),
            'rules and policies': ('policies: [read-all]\nrules:\n  - capability: shell\n    match: ["curl *"]\n'
                                   '    effect: deny\n', [USER_RULE], ['read-all']),
        }
        for name, (local, rules, policies) in cases.items():
            with self.subTest(layout=name):
                self.write(self.local_profile, local)
                self.installer.install()
                data = self.installed()
                self.assertEqual(self.adapter_rules + rules, data['rules'])
                self.assertEqual(policies, data.get('policies'))
                self.assert_owned_and_checked()

    def test_unmergeable_local_profile_is_refused_with_instructions_and_nothing_written(self):
        cases = {
            'unknown key': 'rules: []\nallow_all: true\n',
            'flow rules': 'rules: [{capability: all, effect: deny}]\n',
            'mapping instead of list': 'rules:\n  capability: all\n',
            'tab indentation': 'rules:\n\t- capability: all\n',
            'second document': 'rules: []\n---\nrules: []\n',
            'repeated key': 'rules: []\nrules: []\n',
            'inconsistent indentation': 'rules:\n    - capability: all\n  - capability: shell\n',
        }
        for name, local in cases.items():
            with self.subTest(case=name):
                self.write(self.local_profile, local)
                with self.assertRaisesRegex(kiro.InstallConflict, rf'{self.local_profile}.*`rules:`.*--skip-permission-profile'):
                    self.installer.install()
                self.assertFalse(self.profile.exists())
                self.assertFalse(self.installer.manifest_path.exists())

    def test_unmergeable_or_non_utf8_user_profile_is_left_in_place(self):
        for name, content in (('unknown key', b'trust_all: true\n'), ('latin-1', b'# pol\xedtica\nrules: []\n')):
            with self.subTest(case=name):
                self.profile.parent.mkdir(parents=True, exist_ok=True)
                self.profile.write_bytes(content)
                with self.assertRaisesRegex(kiro.InstallConflict, str(self.profile)):
                    self.installer.install()
                self.assertEqual(content, self.profile.read_bytes())
                self.assertFalse(self.local_profile.exists())
                self.assertFalse(self.installer.manifest_path.exists())

    def test_check_compares_with_adapter_plus_local_and_reinstall_follows_local_edits(self):
        self.write(self.local_profile, USER_PROFILE)
        self.installer.install()
        self.assertEqual(self.adapter_rules + [USER_RULE], self.installed()['rules'])
        self.write(self.local_profile, 'rules:\n  - capability: web_fetch\n    effect: deny\n')
        lines = self.installer.validate()
        self.assertEqual(['FALHA', f'divergente: {self.profile}'], [lines[0], *[l for l in lines if 'permissions' in l]])
        self.installer.install()
        self.assertEqual(self.adapter_rules + [{'capability': 'web_fetch', 'effect': 'deny'}],
                         self.installed()['rules'])
        self.assert_owned_and_checked()

    def test_skip_permission_profile_ignores_the_local_profile(self):
        self.write(self.local_profile, 'trust_all: true\n')
        skipping = kiro.Installer(ROOT, ROOT / 'harness/kiro', self.home, integrations=False,
                                  install_permission_profile=False)
        skipping.install()
        self.assertFalse(self.profile.exists())
        self.assertNotEqual('FALHA', skipping.validate()[0])


class DefaultAgentTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.user_home = Path(temp.name).resolve()
        home_patch = patch.object(kiro.Path, 'home', return_value=self.user_home)
        home_patch.start()
        self.addCleanup(home_patch.stop)

    def installer(self, install_profile: bool = True):
        installer = kiro.Installer(ROOT, ROOT / 'harness/kiro', self.user_home / '.kiro', integrations=False,
                                   install_permission_profile=install_profile)
        self.assertTrue(installer.global_scope)
        return installer

    def install(self, cli: FakeKiroCli, install_profile: bool = True):
        installer = self.installer(install_profile)
        with patch.object(kiro.subprocess, 'run', side_effect=cli):
            log = installer.install()
        return installer, log

    def test_profile_replaces_a_different_default_agent_and_records_it(self):
        cli = FakeKiroCli('custom-agent')
        installer, log = self.install(cli)
        self.assertEqual('harness', cli.default)
        self.assertEqual('custom-agent', installer.load_manifest()['previous_default_agent'])
        self.assertEqual(kiro.MANIFEST_VERSION, installer.load_manifest()['version'])
        self.assertTrue(any(line.startswith('aviso: chat.defaultAgent era custom-agent') for line in log), log)
        self.assertTrue((installer.home / 'settings/permissions.yaml').is_file())

    def test_reinstall_keeps_the_recorded_previous_default_agent(self):
        cli = FakeKiroCli('custom-agent')
        self.install(cli)
        installer, log = self.install(cli)
        self.assertEqual(['harness'], cli.writes)
        self.assertEqual('custom-agent', installer.load_manifest()['previous_default_agent'])
        self.assertIn('ok: chat.defaultAgent = harness', log)

    def test_unset_default_agent_is_set_without_a_previous_value(self):
        cli = FakeKiroCli(None)
        installer, _ = self.install(cli)
        self.assertEqual('harness', cli.default)
        self.assertNotIn('previous_default_agent', installer.load_manifest())

    def test_skip_permission_profile_keeps_the_user_selected_agent(self):
        cli = FakeKiroCli('custom-agent')
        installer, log = self.install(cli, install_profile=False)
        self.assertEqual([], cli.writes)
        self.assertEqual('custom-agent', cli.default)
        self.assertNotIn('previous_default_agent', installer.load_manifest())
        self.assertTrue(any('custom-agent; mantido' in line for line in log), log)

    def test_failed_switch_names_the_previous_agent(self):
        cli = FakeKiroCli('custom-agent', accepts_writes=False)
        with self.assertRaisesRegex(kiro.InstallConflict, 'valor anterior: custom-agent'):
            self.install(cli)

    def test_manifest_with_invalid_previous_default_agent_is_refused(self):
        installer = self.installer()
        installer.manifest_path.parent.mkdir(parents=True)
        installer.manifest_path.write_text(json.dumps(
            {'version': kiro.MANIFEST_VERSION, 'files': {}, 'links': {}, 'previous_default_agent': 7}))
        with self.assertRaisesRegex(kiro.InstallConflict, 'manifesto inválido'):
            installer.load_manifest()


if __name__ == '__main__':
    unittest.main()
