"""Publish a journaled note: freeze the previous version, write, repair links, queue indexing."""
from kb.app import index_sync, journal as journals
from kb.app.context import Context
from kb.app.journal import Journal
from kb.app.repair import repair
from kb.note.model import Note
from kb.note.versioning import freeze, history_path


def publish(journal: Journal, approved: Note, context: Context) -> str | None:
    """Apply one publication to disk; repeating it after a crash converges. Returns the frozen path."""
    errors = preserve_previous(journal, approved, context)
    if errors:
        raise RuntimeError(f'Publication of {journal.path} cannot resume: ' + '; '.join(errors))
    context.store.write(approved)
    repair(context, approved, journal.descriptions, publishing=True)
    operations = [index_sync.upsert_operation(approved)]
    frozen = None
    if _supersedes(journal, approved):
        frozen = history_path(journal.path, journal.base_version, journal.at)
        operations.append(index_sync.retire_operation(journal.path, journal.base_id,
                                                      journal.base_version, journal.at, journal.reason))
    index_sync.enqueue(context.store, operations)
    journals.finish(context.store, journal.path)
    return frozen


def resume_publications(context: Context) -> tuple[str, ...]:
    """Finish every interrupted publication from its journal, then clear orphan receipts."""
    resumed = []
    for path in journals.unfinished(context.store):
        journal, approved = journals.load(context.store, path)
        publish(journal, approved, context)
        resumed.append(path)
    for path in journals.orphan_receipts(context.store):
        journals.finish(context.store, path)
    return tuple(resumed)


def preserve_previous(journal: Journal, approved: Note, context: Context) -> tuple[str, ...]:
    if not _supersedes(journal, approved):
        return ()
    path = journal.path
    frozen_path = history_path(path, journal.base_version, journal.at)
    previous = context.store.read(path)
    if previous.frontmatter.id != journal.base_id:
        return ('Active identity changed during publication',)
    if previous.frontmatter.version == approved.frontmatter.version:
        if not context.store.exists(frozen_path):
            return ('Published revision has no frozen predecessor',)
        return ()
    if previous.frontmatter.version != journal.base_version:
        return ('Active version changed during publication',)
    update = freeze(previous, approved, at=journal.at, reason=journal.reason)
    if not hasattr(update, 'frozen'):
        return tuple(f'{issue.field}: {issue.message}' for issue in update.issues)
    if context.store.exists(frozen_path):
        if context.store.read(frozen_path, path) != update.frozen.note:
            return ('Frozen version collision',)
    else:
        context.store.write(update.frozen.note, frozen_path)
    return ()


def _supersedes(journal: Journal, approved: Note) -> bool:
    return journal.updating and approved.frontmatter.version != journal.base_version
