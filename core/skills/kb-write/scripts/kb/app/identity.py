from kb.app.catalog import legacy_candidate, note_path
from kb.app.context import Context
from kb.note.model import Note


def identity_conflicts(note: Note, context: Context) -> tuple[str, ...]:
    for path in context.store.paths():
        if not note_path(path) or legacy_candidate(context.store, path):
            continue
        existing = context.store.read(path)
        if existing.frontmatter.id == note.frontmatter.id and existing.path != note.path:
            return ('The note id already belongs to a different path',)
    return ()
