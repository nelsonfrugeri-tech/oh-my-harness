"""Durable record of one in-flight publication, so an interrupted ``kb write`` resumes exactly.

It is not a note state: the receipt is the already validated active note, and the journal
holds the inputs that must not change on resume (frozen timestamp, reason, base version).
"""
import json
from dataclasses import asdict, dataclass

from kb.app.catalog import note_path
from kb.app.ports import NoteStorePort
from kb.note.model import Note

FOLDER = '.publishing'


@dataclass(frozen=True)
class Journal:
    path: str
    reason: str
    descriptions: tuple[tuple[str, str], ...]
    updating: bool
    base_id: str | None
    base_version: int | None
    at: str


def paths(path: str) -> tuple[str, str]:
    folder = path.rsplit('/', 1)[0]
    return f'{folder}/{FOLDER}/journal.json', f'{folder}/{FOLDER}/receipt.md'


def save(store: NoteStorePort, journal: Journal, approved: Note) -> None:
    journal_path, receipt = paths(journal.path)
    # The journal is the completion marker, so it is written last and removed first.
    store.write(approved, receipt)
    store.write_text(journal_path, json.dumps(asdict(journal), ensure_ascii=False))


def load(store: NoteStorePort, path: str) -> tuple[Journal, Note]:
    journal_path, receipt = paths(path)
    raw = json.loads(store.read_text(journal_path))
    raw['descriptions'] = tuple(tuple(item) for item in raw['descriptions'])
    return Journal(**raw), store.read(receipt, path)


def finish(store: NoteStorePort, path: str) -> None:
    journal_path, receipt = paths(path)
    store.remove(journal_path)
    store.remove(receipt)
    store.prune((journal_path.rsplit('/', 1)[0],))


def unfinished(store: NoteStorePort) -> tuple[str, ...]:
    found = []
    for file in store.files():
        parts = file.split('/')
        if len(parts) > 3 and parts[-2:] == [FOLDER, 'journal.json']:
            logical = '/'.join(parts[:-2]) + '/' + parts[-3] + '.md'
            if note_path(logical):
                found.append(logical)
    return tuple(found)


def orphan_receipts(store: NoteStorePort) -> tuple[str, ...]:
    """Receipts left after the journal was removed; only cleanup remains for them."""
    found = []
    for file in store.files():
        parts = file.split('/')
        if len(parts) > 3 and parts[-2:] == [FOLDER, 'receipt.md']:
            logical = '/'.join(parts[:-2]) + '/' + parts[-3] + '.md'
            if not store.exists(paths(logical)[0]):
                found.append(logical)
    return tuple(found)
