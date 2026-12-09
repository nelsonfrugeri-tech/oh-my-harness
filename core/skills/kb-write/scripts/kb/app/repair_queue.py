import json
from dataclasses import replace

from kb.app import index_sync
from kb.app.context import Context
from kb.note.model import Note

QUEUE_PATH = '.repair.json'


def save_repairs(context: Context, notes: tuple[Note, ...]) -> None:
    if not notes:
        return
    entries = [{'path': note.path.relative_path, 'id': note.frontmatter.id,
                'version': note.frontmatter.version, 'parent': note.frontmatter.parent,
                'related': list(note.frontmatter.related), 'children': list(note.frontmatter.children)}
               for note in notes]
    context.store.write_text(QUEUE_PATH, json.dumps(entries, ensure_ascii=False))


def resume_repairs(context: Context) -> None:
    if not context.store.exists(QUEUE_PATH):
        return
    entries = json.loads(context.store.read_text(QUEUE_PATH))
    operations = []
    for entry in entries:
        note = context.store.read(entry['path'])
        if (note.frontmatter.id, note.frontmatter.version) != (entry['id'], entry['version']):
            raise RuntimeError('Graph repair revision changed; repair must finish before publication')
        updated = replace(note, frontmatter=replace(note.frontmatter, parent=entry['parent'],
                          related=tuple(entry['related']), children=tuple(entry['children'])))
        if updated != note:
            context.store.write(updated)
        # Queued upsert also restores missing derived points; replay survives failure after disk write.
        operations.append(index_sync.upsert_operation(updated))
    index_sync.enqueue(context.store, operations)
    context.store.remove(QUEUE_PATH)
