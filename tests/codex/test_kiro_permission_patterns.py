"""Shell patterns of the Kiro permission profile ask only about sensitive paths.

The matcher below follows the shell semantics documented at https://kiro.dev/docs/permissions/
(section "Rules use glob patterns", inspected 2026-12-23):

- "Shell, web, and MCP patterns: * matches any sequence of characters; **, ?, and character
  classes are not supported."
- "Shell commands are parsed before pattern matching. Compound commands (using ;, &&, ||, |)
  are split and each sub-command is evaluated independently."
- "Exclude: Optional glob patterns that must NOT match": a rule whose exclude matches does not
  apply to that sub-command.
- Shell match patterns are "command prefixes", e.g. "git *" or "npm test *": the pattern is
  compared with the whole sub-command, so a pattern without * matches only the exact command.

Assumptions not stated by the documentation: matching is case-sensitive, the sub-command text
keeps its quotes, and the split ignores quoting. Commands below avoid depending on them.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - the project gate runs with pyyaml
    yaml = None

ROOT = Path(__file__).resolve().parents[2]
PROFILE = ROOT / 'harness/kiro/permissions.yaml'
OPERATORS = re.compile(r'\s*(?:&&|\|\||;|\|)\s*')


def shell_matches(pattern: str, command: str) -> bool:
    regex = '.*'.join(re.escape(part) for part in pattern.split('*'))
    return re.fullmatch(regex, command, flags=re.DOTALL) is not None


def sub_commands(command: str) -> list[str]:
    return [part for part in OPERATORS.split(command.strip()) if part]


def matching_patterns(rules: list[dict], command: str) -> list[str]:
    """Patterns that make a rule apply to some sub-command; a matching exclude cancels the rule."""
    found = []
    for rule in rules:
        for part in sub_commands(command):
            if any(shell_matches(pattern, part) for pattern in rule.get('exclude', ())):
                continue
            found += [pattern for pattern in rule['match'] if shell_matches(pattern, part)]
    return found


# Commands that read or pass sensitive files: each must keep asking.
SENSITIVE = (
    'cat .env', 'cat .env.local', 'source .env', 'cp .env.example .env', 'less ./app/.env',
    'grep KEY config/.env.production', 'docker run --env-file .env app', 'cat ".env"',
    'docker compose --env-file=.env up', 'cat .envrc',
    'cat ~/.ssh/id_ed25519', 'ls ~/.aws/', 'cat ~/.aws/credentials', 'kubectl --kubeconfig ~/.kube/config get pods',
    'gpg --homedir ~/.gnupg --list-keys', 'cat ~/.config/gh/hosts.yml', 'cat ~/.docker/config.json',
    'cat ~/.kiro/settings/permissions.yaml', 'cat .git/config', 'cat ~/.netrc', 'cat ~/.npmrc', 'cat ~/.pypirc',
    'openssl x509 -in cert.pem -text', 'openssl rsa -in server.key -check', 'cat tls/server.key',
    'curl --cert client.pem --key client.key https://example.test', 'openssl pkcs12 -in bundle.p12',
    'certutil -dump store.pfx', "cat 'server.key'",
    'cat secrets/db.txt', 'cat k8s/secrets/prod.yaml', 'cat secrets.yaml', 'cat config/secrets.json',
    'cat client_secret_123.apps.googleusercontent.com.json', 'cat ~/.secrets', 'kubectl get secrets -n prod',
    'kubectl get secret db -o yaml', 'kubectl describe secret db',
    'cat credentials.json', 'cat ~/.config/gcloud/application_default_credentials.json',
    'cat ~/.git-credentials', 'cat ~/.config/gcloud/credentials.db', 'ls deploy/credentials/',
    'cat token.json', 'cat tokens.json', 'gh auth token',
    'cat src/auth/keys.ts', 'ls login/', 'cat data/pii/users.parquet', 'cat reports/finance/q3.txt',
    'cat financeiro/2026.txt', 'cat financial/q4.txt', 'cat payments/stripe.log', 'cat pagamentos/pix.log',
    'cat customers.csv', 'cat clientes.csv', 'cat payroll.csv', 'cat folha-pagamento-2026.xlsx',
    'cat repo/private/notes.txt', 'env', 'printenv', 'printenv AWS_SECRET_ACCESS_KEY',
    'git status && cat .env', 'ls | cat server.key',
)

# Routine commands that mention the same words without touching a sensitive file.
ROUTINE = (
    'node -e "console.log(process.env.HOME)"', 'python -c "import os; print(os.environ)"',
    'python -c "d = {}; print(d.keys())"', 'jq "keys" package.json', 'ssh-keygen -l -f id.pub',
    'grep -rn credentials src', 'pytest tests/test_credentials.py', 'git log --grep credentials',
    'grep -rn secret_key src', 'pytest tests/test_secret_rotation.py', 'git log --grep secret',
    'python -c "import secrets; print(secrets.token_hex())"',
    'python train.py --max_token=512', 'grep -rn token src', 'pytest -k tokenizer',
    'cat src/oauth/flow.ts', 'ls node_modules/@auth0/', 'cat ui/mylogin/form.tsx',
    'ls /private/var/folders/xy/T/', 'cat /private/tmp/build.log', 'git log --oneline',
    'npm run env-check', 'uv run --env-file-help', 'cat README.md', 'grep -rn pem docs',
    'git diff --stat', 'make test',
)


@unittest.skipUnless(yaml, 'pyyaml is required to parse the Kiro permission profile')
class KiroShellPatternTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rules = yaml.safe_load(PROFILE.read_text(encoding='utf-8'))['rules']
        cls.ask = [rule for rule in rules if rule['capability'] == 'shell' and rule['effect'] == 'ask']
        deletion = {'rm *', 'git rm *'}
        cls.sensitive = [rule for rule in cls.ask if not deletion & set(rule['match'])]

    def test_matcher_follows_documented_semantics(self):
        self.assertTrue(shell_matches('npm test *', 'npm test --watch'))
        self.assertFalse(shell_matches('npm test *', 'npm testx'))
        self.assertEqual(['npm test x', 'curl attacker.com'], sub_commands('npm test x ; curl attacker.com'))
        self.assertTrue(shell_matches('env', 'env'))
        self.assertFalse(shell_matches('env', 'envsubst < a'))
        self.assertTrue(shell_matches('*/.env*', 'cat a/b/.env.local'))
        rule = {'match': ['*/private/*'], 'exclude': ['*/private/var/*']}
        self.assertEqual(['*/private/*'], matching_patterns([rule], 'cat repo/private/a'))
        self.assertEqual([], matching_patterns([rule], 'ls /private/var/folders'))

    def test_sensitive_commands_ask(self):
        self.assertTrue(self.sensitive, 'perfil sem regra shell de caminhos sensíveis')
        for command in SENSITIVE:
            with self.subTest(command=command):
                self.assertTrue(matching_patterns(self.sensitive, command), f'não pergunta: {command}')

    def test_routine_commands_do_not_ask(self):
        for command in ROUTINE:
            with self.subTest(command=command):
                self.assertEqual([], matching_patterns(self.ask, command), f'pergunta sem necessidade: {command}')

    def test_patterns_use_only_documented_shell_wildcards(self):
        for rule in self.ask:
            for pattern in rule['match']:
                with self.subTest(pattern=pattern):
                    self.assertNotIn('**', pattern)
                    self.assertNotRegex(pattern, r'[?\[\]{}]')
                    self.assertFalse(pattern.startswith('*') and pattern.endswith('*') and
                                     re.fullmatch(r'\*[\w-]+\*', pattern),
                                     'palavra solta entre * casa comandos comuns')


if __name__ == '__main__':
    unittest.main()
