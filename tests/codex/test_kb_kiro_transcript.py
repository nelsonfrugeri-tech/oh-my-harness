import json
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'core/skills/kb-write/scripts'))
from kb.adapters.transcript import TranscriptSource
from kb.adapters.transcript_kiro import KiroTranscriptSource
from kb.app.errors import TranscriptFailure
from kb.app.harvest import Harvested, harvest
from kb.dispatch import dispatch


def rec(kind, **fields):
    return {'id': f'{kind}-id', 'timestamp': '2026-01-01T00:00:00.000Z', 'payload': {'type': kind, **fields}}


def call(identifier, tool, **args):
    return rec('tool_call', toolCallId=identifier, toolName=tool, args=args, status='completed')


def result(identifier, content):
    return rec('tool_result', toolCallId=identifier, content=content, success=True)


class KiroTranscriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.session = Path(self.tmp.name) / 'sess_fixture'
        self.session.mkdir()
        self.path = self.session / 'messages.jsonl'

    def write(self, records, path=None):
        target = path or self.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in records), encoding='utf-8')

    def test_selector_routes_kiro_records_to_kiro_adapter(self):
        from kb.adapters.transcript import _adapter
        self.write([rec('user', content='Olá')])
        self.assertIsInstance(_adapter(str(self.path)), KiroTranscriptSource)

    def test_dispatch_harvest_recovers_messages_tools_remotes_subagents_and_outputs(self):
        self.write([rec('session_start', content='private system prompt /metadata/only'),
                    rec('agent_note', content='<session_context>private</session_context>'),
                    rec('steering_inclusion', documents=['file:///private/steering.md']),
                    rec('user', content='Leia https://example.org/docs agora.'),
                    call('remote', 'execute_bash', command="git remote -v; cat '/tmp/My Project/note.md'"),
                    result('remote', 'origin https://example.org/project (fetch)'),
                    call('write', 'fs_write', path='/tmp/example.md', text='conteúdo'),
                    result('write', 'ok'),
                    call('deferred', 'tool_call', tool_id='tool::playwright::browser_navigate',
                         arguments={'url': 'https://example.org/browser'}),
                    result('deferred', 'navegou'),
                    rec('sub_agent_start', prompt='Pesquise https://example.org/sub-prompt'),
                    rec('sub_agent_complete', response='Achei https://example.org/sub-response')])
        self.write([rec('assistant', content='Subagent viu https://example.org/sub-execution', operationType='Say')],
                   self.session / 'sub-executions' / 'child.jsonl')
        (self.session / 'tool-outputs').mkdir()
        (self.session / 'tool-outputs' / 'web_fetch-1.txt').write_text('Página https://example.org/offloaded', encoding='utf-8')
        result_ = dispatch(SimpleNamespace(command='harvest', transcript=str(self.path)), None)
        self.assertIsInstance(result_, Harvested)
        values = {(c.kind.value, c.value) for c in result_.candidates}
        for expected in (('urls', 'https://example.org/docs'), ('repos', 'https://example.org/project'),
                         ('paths', '/tmp/My Project/note.md'), ('paths', '/tmp/example.md'),
                         ('urls', 'https://example.org/browser'), ('urls', 'https://example.org/sub-prompt'),
                         ('urls', 'https://example.org/sub-response'), ('urls', 'https://example.org/sub-execution'),
                         ('urls', 'https://example.org/offloaded')):
            self.assertIn(expected, values)
        self.assertNotIn(('paths', '/metadata/only'), values)
        self.assertFalse(any('private' in v for _, v in values))

    def test_load_excludes_reasoning_instructions_and_filters_secrets(self):
        self.write([rec('session_start', content='private system prompt'),
                    rec('agent_note', content='private session context'),
                    rec('assistant', content='private reasoning', operationType='Reasoning', reasoningSignature='sig'),
                    rec('assistant', content='Mensagem https://example.org/public password=fixture-secret', operationType='Say'),
                    call('secret', 'web_fetch', url='https://example.org/fetch', headers={'authorization': 'secret-fixture'}),
                    result('secret', 'Resultado público.')])
        adapter = TranscriptSource()
        text = adapter.load(str(self.path))
        for included in ('https://example.org/public', 'https://example.org/fetch', 'Resultado público.'):
            self.assertIn(included, text)
        for excluded in ('private system prompt', 'private session context', 'private reasoning',
                         'fixture-secret', 'secret-fixture'):
            self.assertNotIn(excluded, text)
        self.assertIsInstance(harvest(adapter, str(self.path)), Harvested)

    def test_unknown_shapes_and_unpaired_outputs_fail_with_safe_diagnostic(self):
        cases = ([rec('user', content='ok'), rec('future_evidence', text='private-fixture')],
                 [rec('user', content='ok'), result('absent', 'private-fixture')],
                 [rec('assistant', content='private-fixture', operationType='Future')],
                 [rec('user', content=['private-fixture'])],
                 [call('dup', 'execute_bash', command='true'), call('dup', 'execute_bash', command='true')],
                 [rec('user', content='ok'), {'id': 'x', 'payload': 'private-fixture'}])
        for records in cases:
            with self.subTest(records=records):
                self.write(records)
                with self.assertRaises(TranscriptFailure) as raised:
                    KiroTranscriptSource().load(str(self.path))
                self.assertNotIn('private-fixture', str(raised.exception))

    def test_transcript_with_only_administrative_records_has_no_evidence(self):
        self.write([rec('session_start', content='prompt'), rec('turn_start'), rec('turn_end')])
        with self.assertRaisesRegex(TranscriptFailure, 'no supported message content'):
            KiroTranscriptSource().load(str(self.path))

    def test_symlinked_artifacts_outside_session_are_ignored(self):
        outside = Path(self.tmp.name) / 'outside.txt'
        outside.write_text('https://example.org/outside', encoding='utf-8')
        self.write([rec('user', content='Olá')])
        (self.session / 'tool-outputs').mkdir()
        (self.session / 'tool-outputs' / 'link.txt').symlink_to(outside)
        self.assertNotIn('outside', KiroTranscriptSource().load(str(self.path)))


    def test_linked_artifact_directories_are_not_traversed(self):
        self.write([rec('user', content='Olá')])
        empty_directory = Path(self.tmp.name) / 'empty-artifacts'
        empty_directory.mkdir()
        for name in ('sub-executions', 'tool-outputs'):
            (self.session / name).symlink_to(empty_directory, target_is_directory=True)

        with patch.object(Path, 'rglob') as traverse:
            self.assertEqual(TranscriptSource().load(str(self.path)), 'Olá')
            traverse.assert_not_called()


if __name__ == '__main__':
    unittest.main()
