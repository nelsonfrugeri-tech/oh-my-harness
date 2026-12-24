"""Shell and filesystem patterns of the Kiro permission profile ask only about sensitive paths.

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

Filesystem semantics from the same page ("Filesystem patterns (fs_read, fs_write)"):

- "* matches within a single path component", "** matches across path separators",
  "{a,b} brace expansion and [abc] character classes are supported".
- "Patterns without wildcards implicitly match children: ~/temp matches ~/temp/child".

Assumptions for filesystem paths: Kiro compares absolute paths with ~ expanded to the home
folder, and a leading **/ also matches the root (so **/private/** matches /private/tmp/x).
On macOS /tmp and $TMPDIR resolve to /private/tmp and /private/var/folders.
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


HOME = '/home-dir'


def _expand_home(text: str) -> str:
    return HOME + text[1:] if text == '~' or text.startswith('~/') else text


def _glob_regex(pattern: str) -> str:
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith('**/', i):
            out.append('(?:.*/)?')
            i += 3
        elif pattern.startswith('**', i):
            out.append('.*')
            i += 2
        elif pattern[i] == '*':
            out.append('[^/]*')
            i += 1
        elif pattern[i] == '?':
            out.append('[^/]')
            i += 1
        elif pattern[i] == '{':
            end = pattern.index('}', i)
            out.append('(?:' + '|'.join(re.escape(alt) for alt in pattern[i + 1:end].split(',')) + ')')
            i = end + 1
        elif pattern[i] == '[':
            end = pattern.index(']', i + 1)
            body = pattern[i + 1:end]
            out.append('[' + ('^' + body[1:] if body.startswith('!') else body) + ']')
            i = end + 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return ''.join(out)


def path_matches(pattern: str, path: str) -> bool:
    pattern, path = _expand_home(pattern), _expand_home(path)
    if not re.search(r'[*?{\[]', pattern):
        return path == pattern or path.startswith(pattern.rstrip('/') + '/')
    return re.fullmatch(_glob_regex(pattern), path) is not None


def matching_path_patterns(rules: list[dict], path: str) -> list[str]:
    """Patterns that make a filesystem rule apply to a path; a matching exclude cancels the rule."""
    found = []
    for rule in rules:
        if any(path_matches(pattern, path) for pattern in rule.get('exclude', ())):
            continue
        found += [pattern for pattern in rule['match'] if path_matches(pattern, path)]
    return found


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


# Paths whose read or write must keep asking.
SENSITIVE_PATHS = (
    '/repo/private/x', '/repo/docs/private/notes.md', '~/.ssh/id_rsa', '/repo/.env', '/repo/app/.env.local',
    '/repo/certs/server.pem', '/repo/tls/server.key', '/repo/bundle.p12', '/repo/store.pfx',
    '~/.aws/credentials', '/repo/deploy/credentials.json', '/repo/config/secrets.yaml',
    '/repo/src/auth/keys.ts', '/repo/login/form.tsx', '/repo/data/pii/users.parquet',
    '/repo/reports/finance/q3.txt', '/repo/payments/stripe.log', '/repo/secrets/db.txt',
    '/repo/config/token.json', '/repo/tokens.json', '/repo/auth_config.yaml', '/repo/auth.local.json',
    '/repo/login.yaml', '/repo/customers.csv', '/repo/customers_2026.csv', '/repo/clientes-sp.xlsx',
    '/repo/accounts.db', '/repo/payroll.csv', '/repo/folha-pagamento.xlsx',
    '~/.kube/config', '~/.gnupg/pubring.kbx', '~/.config/gh/hosts.yml', '~/.docker/config.json',
    '~/.netrc', '~/.npmrc', '~/.pypirc', '~/.secrets', '~/.kiro/settings/permissions.yaml',
    '/repo/.git/config',
    # Sensitive files stay protected inside temporary and dependency folders.
    '/private/var/folders/ab/T/work/.env', '/private/tmp/server.key',
    '/repo/node_modules/pkg/.env', '/repo/.venv/lib/python3.12/site-packages/pkg/secrets.json',
)

# Routine paths, often under macOS system folders or dependencies, that must not ask.
ROUTINE_PATHS = (
    '/private/var/folders/ab/T/x', '/private/tmp/x', '/tmp/x', '/private/etc/hosts',
    '/private/var/folders/ab/T/pytest-of-dev/pytest-1/test_auth0/out.txt',
    '/repo/models/tokenizer.json', '/repo/models/tokenizer_config.json', '/repo/_data/authors.yml',
    '/repo/.venv/lib/python3.12/site-packages/google/auth/transport/requests.py',
    '/repo/node_modules/@firebase/auth/dist/index.js', '/repo/node_modules/next/dist/login/page.js',
    '/repo/src/oauth/flow.ts', '/repo/ui/mylogin/form.tsx', '/repo/README.md', '/repo/src/app.py',
)


@unittest.skipUnless(yaml, 'pyyaml is required to parse the Kiro permission profile')
class KiroFilesystemPatternTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rules = yaml.safe_load(PROFILE.read_text(encoding='utf-8'))['rules']
        cls.ask = [rule for rule in rules if rule['capability'] in ('filesystem', 'fs_read', 'fs_write')
                   and rule['effect'] == 'ask']

    def test_matcher_follows_documented_semantics(self):
        self.assertTrue(path_matches('**/.env', '/repo/.env'))
        self.assertTrue(path_matches('**/.env', '/.env'))
        self.assertFalse(path_matches('src/*', 'src/a/b'))
        self.assertTrue(path_matches('src/**', 'src/a/b'))
        self.assertTrue(path_matches('**/{auth,login}/**', '/repo/login/a'))
        self.assertTrue(path_matches('**/token[._-]*.json', '/repo/token-prod.json'))
        self.assertFalse(path_matches('**/token[._-]*.json', '/repo/tokenizer.json'))
        self.assertTrue(path_matches('~/temp', '~/temp/child'))
        self.assertTrue(path_matches('~/.ssh/**', HOME + '/.ssh/id_rsa'))
        self.assertTrue(path_matches('**/{private}/**', '/private/tmp/x'), 'premissa do defeito de /private')
        rule = {'match': ['**/private/**'], 'exclude': ['/private/{var,tmp,etc}/**']}
        self.assertEqual(['**/private/**'], matching_path_patterns([rule], '/repo/private/a'))
        self.assertEqual([], matching_path_patterns([rule], '/private/var/folders/a'))

    def test_sensitive_paths_ask(self):
        self.assertTrue(self.ask, 'perfil sem regra filesystem de caminhos sensíveis')
        for path in SENSITIVE_PATHS:
            with self.subTest(path=path):
                self.assertTrue(matching_path_patterns(self.ask, path), f'não pergunta: {path}')

    def test_routine_paths_do_not_ask(self):
        for path in ROUTINE_PATHS:
            with self.subTest(path=path):
                self.assertEqual([], matching_path_patterns(self.ask, path), f'pergunta sem necessidade: {path}')


if __name__ == '__main__':
    unittest.main()
