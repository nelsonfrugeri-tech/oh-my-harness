"""Search-index work queued on disk, so a note is published even while Qdrant is unavailable.

Disk is the source of truth. Each operation is idempotent and re-reads the note from disk, so a
replay after a crash or outage converges to the same index state.
"""
import json
from dataclasses import dataclass, replace

from kb.app.context import Context
from kb.app.ports import NoteStorePort
from kb.note.model import Note
from kb.note.versioning import history_path
from kb.note.vocabulary import Status
from kb.search.payload import embed_text, point_id

QUEUE_PATH = '.index-queue.json'
# Unavailable backend (RuntimeError, OSError, ImportError) or a note the index refuses (ValueError).
_INDEX_FAILURES = (OSError, RuntimeError, ImportError, ValueError)


@dataclass(frozen=True)
class Drained:
    remaining: int
    error: str | None = None


def upsert_operation(note: Note) -> dict:
    return {'op': 'upsert', 'path': note.path.relative_path,
            'id': note.frontmatter.id, 'version': note.frontmatter.version}


def retire_operation(path: str, identifier: str, version: int, at: str, reason: str) -> dict:
    return {'op': 'retire', 'path': path, 'id': identifier, 'version': version,
            'history': history_path(path, version, at), 'at': at, 'reason': reason}


def enqueue(store: NoteStorePort, operations: list[dict]) -> None:
    queued = queued_operations(store)
    before = len(queued)
    for operation in operations:
        if operation not in queued:
            queued.append(operation)
    if len(queued) != before:
        store.write_text(QUEUE_PATH, json.dumps(queued, ensure_ascii=False))


def queued_operations(store: NoteStorePort) -> list[dict]:
    if not store.exists(QUEUE_PATH):
        return []
    return json.loads(store.read_text(QUEUE_PATH))


def drain(context: Context) -> Drained:
    queued = queued_operations(context.store)
    if not queued:
        return Drained(0)
    if context.index is None or context.embedder is None:
        return Drained(len(queued), context.index_unavailable or 'Search index unavailable')
    for position, operation in enumerate(queued):
        try:
            _apply(operation, context)
        except _INDEX_FAILURES as error:
            context.store.write_text(QUEUE_PATH, json.dumps(queued[position:], ensure_ascii=False))
            return Drained(len(queued) - position, f'{type(error).__name__}: {error}')
    context.store.remove(QUEUE_PATH)
    return Drained(0)


def _apply(operation: dict, context: Context) -> None:
    store = context.store
    if operation['op'] == 'upsert':
        if not store.exists(operation['path']):
            return
        note = store.read(operation['path'])
        current = (note.frontmatter.id, note.frontmatter.version)
        # A newer version replaced this one; its retire operation indexes the frozen copy.
        if current == (operation['id'], operation['version']) and note.frontmatter.status is Status.ACTIVE:
            _upsert(note, context)
        return
    identifier = point_id(operation['id'], operation['version'])
    if not context.index.has_point(identifier):
        if not store.exists(operation['history']):
            return
        frozen = store.read(operation['history'], operation['path'])
        # The index accepts only active notes; the payload below marks the point superseded.
        _upsert(replace(frozen, frontmatter=replace(frozen.frontmatter, status=Status.ACTIVE,
                        superseded_at=None, superseded_reason=None)), context)
    context.index.set_payload(identifier, {
        'status': 'superseded', 'path': operation['history'],
        'superseded_at': operation['at'], 'superseded_reason': operation['reason']})


def _upsert(note: Note, context: Context) -> None:
    context.index.upsert(note, context.embedder.embed(embed_text(note)))
