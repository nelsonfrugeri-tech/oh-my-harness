import unittest
import os
from dataclasses import replace
from uuid import UUID

import test_kb_note_bundle as fixtures
from kb.app.catalog import published
from kb.app.check import check
from kb.app.outcomes import Published, Rejected
from kb.app.sync import sync


class PublicationRegressions(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.PublicationTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.store = self.fixture.store
        self.context = self.fixture.context

    def publish(self, name='modelo', number=1):
        note = replace(self.fixture.note, path=replace(self.fixture.note.path, name=name),
                       frontmatter=replace(self.fixture.note.frontmatter,
                                           id=str(UUID(int=UUID('34e7a6fe-fc09-4b5d-af42-4b6f0828b350').int + number))))
        self.assertIsInstance(self.fixture.propose(note), Published)
        return self.store.read(note.path.relative_path)

    def update(self, note):
        return self.fixture.propose(note, 'O contexto mudou para documentar os fatos do projeto.')

    def history(self):
        return [p for p in self.store.paths() if '/.history/' in p]

    def test_approved_is_a_valid_note_name_and_history_is_preserved(self):
        note = self.publish('approved')
        updated = replace(note, frontmatter=replace(note.frontmatter, title='Referência revisada do projeto'))
        self.assertEqual(2, self.update(updated).version)
        self.assertEqual(1, len(self.history()))
        self.assertEqual(1, len(published(self.store)))
        self.assertEqual(2, check(self.context).notes)

    def test_link_change_keeps_the_version_and_mirrors_the_target(self):
        first, other = self.publish(), self.publish('outra', 2)
        path = first.path.relative_path
        changed = replace(first, frontmatter=replace(first.frontmatter, related=(other.path.relative_path,)))
        self.assertEqual(1, self.update(changed).version)
        self.assertEqual(first.frontmatter.updated_at, self.store.read(path).frontmatter.updated_at)
        self.assertEqual((path,), self.store.read(other.path.relative_path).frontmatter.related)
        self.assertEqual([], self.history())

    def test_unrelated_notes_do_not_receive_remote_writes(self):
        self.publish()
        self.fixture.index.notes.clear()
        self.fixture.index.payloads.clear()
        self.publish('outra', 2)
        self.assertEqual(1, len(self.fixture.index.notes))
        self.assertEqual([], self.fixture.index.payloads)

    def test_conflict_copy_and_trash_do_not_block_writes(self):
        note = self.publish()
        self.store.write_text(note.path.relative_path.replace('modelo.md', 'modelo 2.md'), 'conflict')
        self.store.write_text('.trash/old.md', 'trash')
        self.assertIsInstance(self.update(note), Published)
        self.assertTrue(any('modelo 2.md' in issue for issue in check(self.context).errors))

    def test_reason_is_normalized_before_publication(self):
        note = self.publish()
        self.assertIsInstance(self.fixture.propose(note, ' ' * 20 + 'Razão válida.'), Rejected)

    def test_neighbor_index_failure_is_queued_and_replayed_by_sync(self):
        parent = self.publish()
        child = replace(self.fixture.note, path=replace(self.fixture.note.path, name='filha'),
                        frontmatter=replace(self.fixture.note.frontmatter, id=str(UUID(int=2, version=4)),
                                            parent=parent.path.relative_path))
        original = self.fixture.index.upsert
        def fail_neighbor(note, vector):
            if note.path == parent.path:
                raise RuntimeError('neighbor unavailable')
            original(note, vector)
        self.fixture.index.upsert = fail_neighbor
        result = self.fixture.propose(child)
        self.assertFalse(result.indexed)
        self.assertEqual((child.path.relative_path,), self.store.read(parent.path.relative_path).frontmatter.children)
        self.fixture.index.upsert = original
        self.assertEqual(0, sync(self.context).index_queue)
        indexed_parent = [n for n in self.fixture.index.notes if n.path == parent.path][-1]
        self.assertEqual((child.path.relative_path,), indexed_parent.frontmatter.children)
        self.assertTrue(any(note.path == child.path for note in self.fixture.index.notes))

    def test_crash_during_link_repair_is_replayed_by_sync(self):
        parent = self.publish()
        child = replace(self.fixture.note, path=replace(self.fixture.note.path, name='filha'),
                        frontmatter=replace(self.fixture.note.frontmatter, id=str(UUID(int=2, version=4)),
                                            parent=parent.path.relative_path))
        original = self.store.write
        def crash_on_parent(note, destination=None):
            if note.path == parent.path and destination is None:
                raise RuntimeError('crash while repairing parent')
            original(note, destination)
        self.store.write = crash_on_parent
        with self.assertRaisesRegex(RuntimeError, 'crash while repairing parent'):
            self.fixture.propose(child)
        self.store.write = original
        self.assertTrue(self.store.exists('.repair.json'))
        self.assertEqual((child.path.relative_path,), sync(self.context).resumed)
        self.assertFalse(self.store.exists('.repair.json'))
        self.assertEqual((child.path.relative_path,), self.store.read(parent.path.relative_path).frontmatter.children)
        self.assertEqual((), check(self.context).errors)

    def test_approved_note_uuid_cannot_be_reused(self):
        note = self.publish('approved')
        duplicate = replace(note, path=replace(note.path, name='outra'))
        self.assertIsInstance(self.fixture.propose(duplicate), Rejected)

    def test_parent_change_and_removal_preserve_version_and_repair_both_parents(self):
        first, second, child = self.publish('primeira'), self.publish('segunda', 2), self.publish('filha', 3)
        path = child.path.relative_path
        for parent in (first.path.relative_path, second.path.relative_path, None):
            candidate = replace(self.store.read(path), frontmatter=replace(
                self.store.read(path).frontmatter, parent=parent))
            self.assertEqual(1, self.update(candidate).version)
            current = self.store.read(path)
            self.assertEqual(child.frontmatter.updated_at, current.frontmatter.updated_at)
            for ancestor in (first, second):
                expected = (path,) if ancestor.path.relative_path == parent else ()
                self.assertEqual(expected, self.store.read(ancestor.path.relative_path).frontmatter.children)
        self.assertEqual([], self.history())

    def test_external_repair_cannot_change_an_unfinished_publication(self):
        from kb.app.repair import repair
        first, other = self.publish(), self.publish('outra', 2)
        changed = replace(first, frontmatter=replace(first.frontmatter, title='Referência revisada do projeto'))
        original = self.store.write
        def crash_after_history(note, destination=None):
            original(note, destination)
            if destination and '/.history/' in destination:
                raise RuntimeError('publication interrupted')
        self.store.write = crash_after_history
        with self.assertRaisesRegex(RuntimeError, 'publication interrupted'):
            self.update(changed)
        self.store.write = original
        source = replace(other, frontmatter=replace(other.frontmatter, related=(first.path.relative_path,)))
        before = {path: self.store.read_text(path) for path in self.store.files()}
        with self.assertRaisesRegex(RuntimeError, 'Finish the interrupted publication'):
            repair(self.context, source, ())
        self.assertEqual(before, {path: self.store.read_text(path) for path in self.store.files()})
        self.assertEqual((first.path.relative_path,), sync(self.context).resumed)
        self.assertEqual(2, self.store.read(first.path.relative_path).frontmatter.version)

    @unittest.skipUnless(os.environ.get('OMH_KB_TEST_QDRANT_URL'),
                         'isolated Qdrant endpoint not provided')
    def test_qdrant_supersedes_previous_point_and_restores_a_missing_neighbor(self):
        from uuid import uuid4
        from qdrant_client import models
        from kb.adapters.qdrant import QdrantIndex
        from kb.search.model import Embedding, SparseWeight
        from kb.search.payload import point_id
        collection = 'publication-regression-' + uuid4().hex
        index = QdrantIndex(os.environ['OMH_KB_TEST_QDRANT_URL'], collection=collection)
        self.addCleanup(index.client.close)
        index.ensure_collection(dimension=3)
        self.addCleanup(index.client.delete_collection, collection)
        class Embedder:
            def embed(self, text):
                return Embedding((1.0, 0.0, 0.0), (SparseWeight(1, 1.0),))
        self.context = replace(self.context, index=index, embedder=Embedder())
        self.fixture.context = self.context
        parent = self.publish()
        parent_id = point_id(parent.frontmatter.id, 1)
        index.client.delete(collection, models.PointIdsList(points=[parent_id]), wait=True)
        self.assertFalse(index.has_point(parent_id))
        child = replace(self.fixture.note, path=replace(self.fixture.note.path, name='filha'),
                        frontmatter=replace(self.fixture.note.frontmatter, id=str(UUID(int=2, version=4)),
                                            parent=parent.path.relative_path))
        self.assertTrue(self.fixture.propose(child).indexed)
        self.assertEqual([child.path.relative_path], index.client.retrieve(collection, [parent_id])[0].payload['children'])
        revised = replace(self.store.read(parent.path.relative_path), frontmatter=replace(
            self.store.read(parent.path.relative_path).frontmatter, title='Referência revisada do projeto'))
        self.assertTrue(self.update(revised).indexed)
        statuses = {point.payload['status'] for point in index.client.retrieve(
            collection, [parent_id, point_id(parent.frontmatter.id, 2)])}
        self.assertEqual({'active', 'superseded'}, statuses)


if __name__ == '__main__':
    unittest.main()
