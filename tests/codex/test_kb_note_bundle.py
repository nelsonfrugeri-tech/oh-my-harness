from __future__ import annotations

import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'core/skills/kb-write/scripts'))
from test_kb_note_domain import MACHINE, sample_note

REASON = 'A referência mudou para explicar a nova decisão do projeto.'
DESCRIPTIONS = (('work/projeto', 'O projeto de exemplo.'), ('work/projeto/notas', 'As notas do projeto.'))


class FixedClock:
    def now(self):
        return '2026-10-02T10:00:00Z'


class RecordingIndex:
    """In-memory search index: ``points`` maps point id to the payload fields tests inspect."""

    def __init__(self):
        self.notes = []
        self.payloads = []
        self.points = {}

    def upsert(self, note, vector):
        from kb.search.payload import point_id
        if note.frontmatter.status.value != 'active':
            raise ValueError('Only active notes may be indexed.')
        self.notes.append(note)
        self.points[point_id(note.frontmatter.id, note.frontmatter.version)] = {
            'status': 'active', 'path': note.path.relative_path}

    def set_payload(self, point_id, fields):
        if point_id not in self.points:
            raise RuntimeError('No point with this id')
        self.payloads.append((point_id, fields))
        self.points[point_id].update(fields)

    def has_point(self, point_id):
        return point_id in self.points

    def statuses(self):
        return sorted(point['status'] for point in self.points.values())


class FixedEmbedder:
    def embed(self, text):
        return (1.0,)


class PublicationTest(unittest.TestCase):
    def setUp(self):
        from kb.adapters.filesystem import FileNoteStore
        from kb.app.context import Context
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = FileNoteStore(Path(self.directory.name))
        self.index = RecordingIndex()
        self.context = Context(self.store, FixedClock(), MACHINE, self.index, FixedEmbedder())
        self.note = sample_note()
        self.path = self.note.path.relative_path

    def propose(self, note=None, reason='', context=None, transcript='Sessão sem entidades.'):
        from kb.app.write import write
        return write(note or self.note, context or self.context, transcript=transcript,
                     reason=reason, descriptions=DESCRIPTIONS)

    def offline(self):
        return replace(self.context, index=None, embedder=None)

    def revised(self, title='Referência revisada do projeto'):
        return replace(self.note, frontmatter=replace(self.note.frontmatter, title=title))

    def history(self):
        return [p for p in self.store.paths() if '/.history/' in p]

    def snapshot(self):
        return {p: self.store.read_text(p) for p in self.store.files()}

    def test_write_publishes_an_active_indexed_note_with_navigation(self):
        from kb.app.catalog import published
        from kb.app.outcomes import Published
        result = self.propose()
        self.assertEqual(Published(self.path, 1, True, None, 0, None), result)
        self.assertEqual('active', self.store.read(self.path).frontmatter.status.value)
        self.assertEqual((self.path,), tuple(n.path.relative_path for n in published(self.store)))
        for index in ('work/projeto/index.md', 'work/index.md', 'index.md'):
            self.assertTrue(self.store.exists(index), index)
        self.assertEqual(['active'], self.index.statuses())
        self.assertFalse(any('/.publishing/' in p or '/.pending/' in p for p in self.store.files()))

    def test_second_write_leaves_one_active_and_one_superseded_version(self):
        from kb.app.catalog import published
        from kb.app.check import check
        self.propose()
        result = self.propose(self.revised(), REASON)
        self.assertEqual((2, True), (result.version, result.indexed))
        self.assertEqual(1, len(published(self.store)))
        self.assertEqual([result.superseded], self.history())
        frozen = self.store.read(result.superseded, self.path)
        self.assertEqual(('superseded', 1, REASON), (frozen.frontmatter.status.value,
                         frozen.frontmatter.version, frozen.frontmatter.superseded_reason))
        active = self.store.read(self.path)
        self.assertEqual(self.note.frontmatter.created_at, active.frontmatter.created_at)
        self.assertEqual(['active', 'superseded'], self.index.statuses())
        self.assertEqual((), check(self.context).errors)

    def test_update_without_reason_writes_nothing(self):
        from kb.app.outcomes import Rejected
        self.propose()
        before = self.snapshot()
        self.assertIsInstance(self.propose(self.revised()), Rejected)
        self.assertEqual(before, self.snapshot())

    def test_identical_rewrite_keeps_the_version(self):
        self.propose()
        self.assertEqual(1, self.propose(reason=REASON).version)
        self.assertEqual([], self.history())

    def test_unavailable_index_saves_the_note_and_sync_indexes_it_later(self):
        from kb.app.check import check
        from kb.app.outcomes import Synced
        from kb.app.sync import sync
        first = self.propose(context=self.offline())
        second = self.propose(self.revised(), REASON, context=self.offline())
        self.assertEqual((False, False), (first.indexed, second.indexed))
        self.assertEqual('Search index unavailable', second.index_error)
        self.assertEqual(2, self.store.read(self.path).frontmatter.version)
        self.assertEqual([], self.index.statuses())
        self.assertEqual(second.index_queue, check(self.context).index_queue)
        self.assertEqual(Synced((), 0, None), sync(self.context))
        # Version 1 was never indexed; sync indexes its frozen copy as superseded.
        self.assertEqual(['active', 'superseded'], self.index.statuses())
        self.assertEqual(0, check(self.context).index_queue)

    def test_index_failure_keeps_the_note_published_and_the_work_queued(self):
        from kb.app.sync import sync
        original = self.index.upsert
        def fail(note, vector):
            raise RuntimeError('simulated outage')
        self.index.upsert = fail
        result = self.propose()
        self.assertEqual((False, 'RuntimeError: simulated outage'), (result.indexed, result.index_error))
        self.assertEqual('active', self.store.read(self.path).frontmatter.status.value)
        self.index.upsert = original
        self.assertEqual(0, sync(self.context).index_queue)
        self.assertEqual(['active'], self.index.statuses())

    def test_crash_after_history_resumes_on_sync_without_duplicate_history(self):
        from kb.app.check import check
        from kb.app.sync import sync
        self.propose()
        original = self.store.write
        def crash_after_history(note, destination=None):
            original(note, destination)
            if destination and '/.history/' in destination:
                raise RuntimeError('crash after history')
        self.store.write = crash_after_history
        with self.assertRaisesRegex(RuntimeError, 'crash after history'):
            self.propose(self.revised(), REASON)
        self.store.write = original
        self.assertTrue(any('unfinished publication' in e for e in check(self.context).errors))
        self.assertEqual((self.path,), sync(self.context).resumed)
        self.assertEqual(2, self.store.read(self.path).frontmatter.version)
        self.assertEqual(1, len(self.history()))
        self.assertEqual((), check(self.context).errors)

    def test_crash_before_history_is_finished_by_the_next_write(self):
        self.propose()
        original = self.store.write
        def crash_before_history(note, destination=None):
            if destination and '/.history/' in destination:
                raise RuntimeError('crash before history')
            original(note, destination)
        self.store.write = crash_before_history
        with self.assertRaisesRegex(RuntimeError, 'crash before history'):
            self.propose(self.revised(), REASON)
        self.store.write = original
        self.assertEqual(1, self.store.read(self.path).frontmatter.version)
        # The next write resumes the journaled revision first, then sees no further change.
        self.assertEqual(2, self.propose(self.revised(), REASON).version)
        self.assertEqual(1, len(self.history()))
        self.assertFalse(any('/.publishing/' in p for p in self.store.files()))

    def test_transcript_and_secret_gates_block_publication(self):
        from kb.app.outcomes import Rejected
        from kb.app.write import write
        missing = write(self.note, self.context, transcript=None, descriptions=DESCRIPTIONS)
        self.assertIn('Transcript unavailable; explicit --approved-degraded is required', missing.errors)
        degraded = write(self.note, self.context, transcript=None, descriptions=DESCRIPTIONS,
                         approved_degraded=True)
        self.assertIn('Sources must record: entidades não foram comprovadas', degraded.errors)
        secret = replace(self.note, sections=(*self.note.sections[:1],
                         replace(self.note.sections[1], text=self.note.sections[1].text + ' password=fixture-value')))
        self.assertIsInstance(self.propose(secret), Rejected)
        self.assertEqual((), self.store.files())

    def test_proposal_without_required_entity_descriptions_is_rejected(self):
        from kb.app.write import write
        from kb.app.outcomes import Rejected
        result = write(self.note, self.context, transcript='Sessão.')
        self.assertIsInstance(result, Rejected)
        self.assertEqual((), self.store.paths())

    def test_check_rejects_an_orphan_index_entry(self):
        from kb.app.check import check
        self.propose()
        path = 'work/projeto/index.md'
        self.store.write_text(path, self.store.read_text(path) + '- [ghost/](ghost/) — Entidade ausente.\n')
        self.assertTrue(any('orphan index' in error for error in check(self.context).errors))

    def test_duplicate_uuid_at_another_path_is_rejected(self):
        from kb.app.outcomes import Rejected
        self.propose()
        duplicate = replace(self.note, path=replace(self.note.path, name='duplicate'))
        self.assertIsInstance(self.propose(duplicate), Rejected)

    def test_parent_child_graph_remains_consistent(self):
        from kb.app.check import check
        from uuid import uuid4
        self.propose()
        child = replace(self.note, path=replace(self.note.path, name='filha'),
                        frontmatter=replace(self.note.frontmatter, id=str(uuid4()), parent=self.path))
        self.propose(child)
        self.assertEqual((child.path.relative_path,), self.store.read(self.path).frontmatter.children)
        self.assertEqual((), check(self.context).errors)
        parent = self.store.read(self.path)
        self.store.write(replace(parent, frontmatter=replace(parent.frontmatter, children=())))
        self.assertTrue(any('inverse parent' in error for error in check(self.context).errors))

    def test_check_validates_frozen_versions_outside_backup(self):
        from kb.app.check import check
        self.propose()
        self.propose(self.revised(), REASON)
        self.assertEqual((), check(self.context).errors)
        frozen = self.history()[0]
        self.store.write_text(frozen, self.store.read_text(frozen).replace('status: superseded', 'status: invalid'))
        self.assertTrue(check(self.context).errors)

    def test_root_index_lists_every_top_level_directory_and_keeps_its_preamble(self):
        from kb.app.check import check
        root = Path(self.directory.name)
        for directory in ('person/familia', 'backup', '.obsidian'):
            (root / directory).mkdir(parents=True)
        self.store.write_text('index.md', '---\nokf_version: "0.2"\n---\n\nLeia backup/INSTRUCTION.md antes.\n')
        self.assertIn('index.md: missing root directory person/', check(self.context).errors)
        self.propose()
        content = self.store.read_text('index.md')
        self.assertTrue(content.startswith('---\nokf_version: "0.2"\n---\n\nLeia backup/INSTRUCTION.md antes.\n'))
        for directory in ('backup', 'person', 'work'):
            self.assertIn(f']({directory}/) — ', content)
        self.assertNotIn('.obsidian', content)
        self.assertFalse(any(e.startswith('index.md:') for e in check(self.context).errors))
        self.propose(self.revised(), REASON)
        self.assertEqual(content, self.store.read_text('index.md'))

    def test_legacy_pending_proposal_blocks_write_until_migrated(self):
        from kb.app.outcomes import Rejected
        self.propose()
        self.store.write_text('work/projeto/notas/modelo/.pending/metadata.json', '{"reason": "", "descriptions": [], '
                              '"approved_degraded": false, "updating": true, "base_id": null, '
                              '"base_version": 1, "at": "2026-10-02T10:00:00Z"}')
        result = self.propose(self.revised(), REASON)
        self.assertIsInstance(result, Rejected)
        self.assertIn('kb migrate-pending', result.errors[0])


if __name__ == '__main__':
    unittest.main()
