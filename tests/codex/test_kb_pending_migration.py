"""Legacy ``.pending/`` proposals are published by ``kb migrate-pending``; dry run is the default."""
import contextlib
import io
import json
import os
import unittest
from dataclasses import replace
from unittest.mock import patch
from uuid import UUID

import test_kb_note_bundle as fixtures
from kb.adapters.markdown import render_note
from kb.app.catalog import published
from kb.app.check import check
from kb.app.migrate import migrate_pending
from kb.app.outcomes import LegacyPlan, Migrated, MigrationPlanned
from kb.cli import main

AT = '2026-10-03T10:00:00Z'
REASON = 'O contexto mudou para documentar os fatos do projeto.'


def pending_text(note):
    text = render_note(note)
    assert '\nstatus: active\n' in text
    return text.replace('\nstatus: active\n', '\nstatus: pending\n', 1)


class PendingMigrationTest(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.PublicationTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.store, self.context = self.fixture.store, self.fixture.context
        other = replace(self.fixture.note, path=replace(self.fixture.note.path, name='outra'),
                        frontmatter=replace(self.fixture.note.frontmatter, id=str(UUID(int=7, version=4))))
        self.fixture.propose(other)
        self.updated_path = other.path.relative_path
        self.new_path = self.fixture.path
        # Legacy update: candidate in .pending/, active v1 untouched.
        revised = replace(other, frontmatter=replace(other.frontmatter, title='Referência revisada do projeto'))
        self.store.write_text('work/projeto/notas/outra/.pending/outra.md', pending_text(revised))
        self.metadata(self.updated_path, updating=True, base_id=other.frontmatter.id, base_version=1)
        # Legacy new note: candidate at its final path, status pending.
        self.store.write_text(self.new_path, pending_text(self.fixture.note))
        self.metadata(self.new_path, updating=False, base_id=None, base_version=None)

    def metadata(self, path, **fields):
        folder = path.rsplit('/', 1)[0]
        raw = {'reason': REASON if fields['updating'] else '', 'descriptions': [], 'approved_degraded': False,
               'at': AT, 'created_dirs': [], **fields}
        self.store.write_text(folder + '/.pending/metadata.json', json.dumps(raw))

    def snapshot(self):
        return {path: self.store.read_text(path) for path in self.store.files()}

    def test_dry_run_reports_every_proposal_and_writes_nothing(self):
        before = self.snapshot()
        result = migrate_pending(self.context, apply=False)
        self.assertEqual(MigrationPlanned((LegacyPlan(self.new_path, False, False, ()),
                                           LegacyPlan(self.updated_path, True, False, ()))), result)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(2, len(check(self.context).pending))

    def test_apply_publishes_every_proposal_and_leaves_no_pending(self):
        result = migrate_pending(self.context, apply=True)
        self.assertEqual(Migrated((self.new_path, self.updated_path), (), 0, None), result)
        self.assertFalse(any('/.pending/' in path for path in self.store.files()))
        self.assertEqual(2, self.store.read(self.updated_path).frontmatter.version)
        self.assertEqual('active', self.store.read(self.new_path).frontmatter.status.value)
        self.assertEqual(2, len(published(self.store)))
        report = check(self.context)
        self.assertEqual(((), (), 0), (report.pending, report.errors, report.index_queue))
        self.assertEqual(['active', 'active', 'superseded'], self.fixture.index.statuses())
        self.assertEqual(MigrationPlanned(()), migrate_pending(self.context, apply=False))

    def test_stale_proposal_is_reported_and_kept_while_others_publish(self):
        self.metadata(self.updated_path, updating=True, base_id=str(UUID(int=7, version=4)), base_version=5)
        result = migrate_pending(self.context, apply=True)
        self.assertEqual((self.new_path,), result.published)
        self.assertEqual(('Active version changed since proposal',), result.rejected[0].errors)
        self.assertTrue(self.store.exists('work/projeto/notas/outra/.pending/metadata.json'))

    def test_started_approval_resumes_from_its_receipt(self):
        current = self.store.read(self.updated_path)
        approved = replace(current, frontmatter=replace(current.frontmatter, title='Título aprovado do projeto',
                           version=2, updated_at=AT))
        self.store.write_text('work/projeto/notas/outra/.pending/.receipt.md', render_note(approved))
        plan = migrate_pending(self.context, apply=False).proposals[1]
        self.assertEqual(LegacyPlan(self.updated_path, True, True, ()), plan)
        migrate_pending(self.context, apply=True)
        active = self.store.read(self.updated_path)
        self.assertEqual(('Título aprovado do projeto', 2), (active.frontmatter.title, active.frontmatter.version))
        self.assertEqual(1, len([p for p in self.store.paths() if '/.history/' in p]))
        self.assertEqual((), check(self.context).errors)

    def test_interrupted_transfer_converges_on_rerun(self):
        original = self.store.remove
        def crash(path):
            if path.endswith('/.pending/metadata.json'):
                raise RuntimeError('crash during transfer')
            original(path)
        self.store.remove = crash
        with self.assertRaisesRegex(RuntimeError, 'crash during transfer'):
            migrate_pending(self.context, apply=True)
        self.store.remove = original
        result = migrate_pending(self.context, apply=True)
        self.assertEqual(0, result.index_queue)
        self.assertEqual(2, self.store.read(self.updated_path).frontmatter.version)
        self.assertEqual(1, len([p for p in self.store.paths() if '/.history/' in p]))
        self.assertEqual(((), ()), (check(self.context).pending, check(self.context).errors))


class RemovedCommandsTest(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.PublicationTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        runtime = patch.dict(os.environ, {'OMH_KB_RUNTIME': self.fixture.directory.name + '/runtime'})
        runtime.start()
        self.addCleanup(runtime.stop)

    def run_cli(self, args):
        output = io.StringIO()
        with patch('kb.cli.build_context', return_value=self.fixture.context), contextlib.redirect_stdout(output):
            code = main(args)
        return code, json.loads(output.getvalue())

    def test_pending_only_commands_answer_with_guidance(self):
        for command, hint in (('approve', 'kb write publishes directly'), ('reject', 'no pending state'),
                              ('move', 'new path')):
            code, result = self.run_cli([command, '--path', 'work/x/y/y.md', '--json'])
            self.assertEqual((2, 'Rejected'), (code, result['status']))
            self.assertIn(hint, result['errors'][0])

    def test_migrate_pending_defaults_to_dry_run_and_sync_reports_queue(self):
        self.assertEqual((0, {'status': 'MigrationPlanned', 'proposals': []}),
                         self.run_cli(['migrate-pending', '--json']))
        self.fixture.propose(context=self.fixture.offline())
        code, result = self.run_cli(['sync', '--json'])
        self.assertEqual((0, 'Synced', 0), (code, result['status'], result['index_queue']))

    def test_unindexed_publication_exits_degraded_but_reports_published(self):
        note_file = self.fixture.directory.name + '/note.md'
        with open(note_file, 'w', encoding='utf-8') as stream:
            stream.write(render_note(self.fixture.note))
        transcript = self.fixture.directory.name + '/session.jsonl'
        with open(transcript, 'w', encoding='utf-8') as stream:
            stream.write(json.dumps({'type': 'user', 'message': {'content': 'Sessão sem entidades.'}}))
        self.fixture.context = self.fixture.offline()
        code, result = self.run_cli(['write', '--path', self.fixture.path, '--file', note_file,
                                     '--transcript', transcript, '--json',
                                     '--description', 'work/projeto=O projeto de exemplo.',
                                     '--description', 'work/projeto/notas=As notas do projeto.'])
        self.assertEqual((4, 'Published', False), (code, result['status'], result['indexed']))
        self.assertEqual('active', self.fixture.store.read(self.fixture.path).frontmatter.status.value)


if __name__ == '__main__':
    unittest.main()
