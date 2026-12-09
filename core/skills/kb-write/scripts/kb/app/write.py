from dataclasses import replace

from kb.app import index_sync, journal as journals, legacy_pending
from kb.app.context import Context
from kb.app.descriptions import validate_descriptions
from kb.app.journal import Journal
from kb.app.outcomes import Published, Rejected
from kb.app.publication import publish, resume_publications
from kb.app.validation import validate_candidate
from kb.note.model import Note
from kb.note.versioning import freeze, needs_new_version
from kb.note.vocabulary import REASON_LIMITS, Status

LEGACY_PENDING = 'Legacy pending proposals exist; run kb migrate-pending (dry-run, then --apply)'


def write(note: Note, context: Context, *, transcript: str | None,
          descriptions: tuple[tuple[str, str], ...] = (), reason: str = '',
          approved_degraded: bool = False) -> Published | Rejected:
    """Validate, then publish as active at once; an update supersedes the previous version."""
    if legacy_pending.find(context.store):
        return Rejected((LEGACY_PENDING,))
    resume_publications(context)
    reason = reason.strip()
    path = note.path.relative_path
    previous = context.store.read(path) if context.store.exists(path) else None
    if previous and previous.frontmatter.status is not Status.ACTIVE:
        return Rejected(('The note path holds a non-active note',))
    if previous and not REASON_LIMITS[0] <= len(reason) <= REASON_LIMITS[1]:
        return Rejected(('Updates require a reason of 30–500 characters',))
    if previous and (note.frontmatter.id != previous.frontmatter.id
                     or note.frontmatter.created_at != previous.frontmatter.created_at):
        return Rejected(('An update must preserve id and created_at',))
    note = replace(note, frontmatter=replace(note.frontmatter, status=Status.ACTIVE))
    errors = validate_candidate(note, context, transcript=transcript, previous=previous,
                                approved_degraded=approved_degraded)
    errors += validate_descriptions(note, context, descriptions)
    if not previous and note.frontmatter.version != 1:
        errors += ('A new note starts at version 1',)
    if errors:
        return Rejected(errors)
    journal = Journal(path, reason, descriptions, previous is not None,
                      previous.frontmatter.id if previous else None,
                      previous.frontmatter.version if previous else None, context.clock.now())
    approved = prepare(note, previous, journal)
    if isinstance(approved, Rejected):
        return approved
    return publish_journaled(journal, approved, context)


def prepare(candidate: Note, previous: Note | None, journal: Journal) -> Note | Rejected:
    """Return the note to publish: a new version when content changed, else the same version."""
    if previous and needs_new_version(previous, candidate):
        update = freeze(previous, candidate, at=journal.at, reason=journal.reason)
        if not hasattr(update, 'frozen'):
            return Rejected(tuple(f'{issue.field}: {issue.message}' for issue in update.issues))
        return update.current
    frontmatter = replace(candidate.frontmatter, status=Status.ACTIVE)
    if previous:
        # Link-only changes keep the version: parent/children/related are derived navigation.
        frontmatter = replace(frontmatter, version=previous.frontmatter.version,
                              updated_at=previous.frontmatter.updated_at)
    return replace(candidate, frontmatter=frontmatter)


def publish_journaled(journal: Journal, approved: Note, context: Context) -> Published:
    journals.save(context.store, journal, approved)
    frozen = publish(journal, approved, context)
    drained = index_sync.drain(context)
    return Published(journal.path, approved.frontmatter.version, drained.remaining == 0,
                     frozen, drained.remaining, drained.error)
