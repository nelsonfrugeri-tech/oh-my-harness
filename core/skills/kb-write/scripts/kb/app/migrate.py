"""Publish proposals left in ``.pending/`` by the removed pending/approve lifecycle."""
from dataclasses import replace

from kb.app import index_sync, journal as journals, legacy_pending
from kb.app.context import Context
from kb.app.descriptions import validate_descriptions
from kb.app.journal import Journal
from kb.app.legacy_pending import LegacyProposal
from kb.app.outcomes import LegacyPlan, Migrated, MigrationPlanned, Rejected
from kb.app.publication import publish, resume_publications
from kb.app.validation import validate_candidate
from kb.app.write import prepare
from kb.note.model import Note
from kb.note.vocabulary import Status


def migrate_pending(context: Context, *, apply: bool) -> MigrationPlanned | Migrated:
    """Dry run by default. With ``apply`` every valid proposal is published as active."""
    if apply:
        _finish_transfers(context)
        resume_publications(context)
    plans = [(proposal, *_plan(proposal, context)) for proposal in legacy_pending.find(context.store)]
    reports = tuple(LegacyPlan(proposal.path, proposal.updating,
                               context.store.exists(legacy_pending.paths(proposal.path)[2]),
                               errors) for proposal, _, _, errors in plans)
    if not apply:
        return MigrationPlanned(reports)
    published = []
    for proposal, journal, approved, errors in plans:
        if errors:
            continue
        journals.save(context.store, journal, approved)
        _remove_legacy(context, proposal)
        publish(journal, approved, context)
        published.append(proposal.path)
    drained = index_sync.drain(context)
    return Migrated(tuple(published), tuple(r for r in reports if r.errors),
                    drained.remaining, drained.error)


def _plan(proposal: LegacyProposal, context: Context) -> tuple[Journal, Note | None, tuple[str, ...]]:
    store = context.store
    journal = Journal(proposal.path, proposal.reason, proposal.descriptions, proposal.updating,
                      proposal.base_id, proposal.base_version, proposal.at)
    receipt = legacy_pending.paths(proposal.path)[2]
    if store.exists(receipt):
        # Approval had started: the receipt is the note it validated; resume it as is.
        return journal, store.read(receipt, proposal.path), ()
    previous = store.read(proposal.path) if proposal.updating else None
    if previous and (previous.frontmatter.id, previous.frontmatter.version) != (
            proposal.base_id, proposal.base_version):
        return journal, None, ('Active version changed since proposal',)
    candidate = store.parse(legacy_pending.candidate_text(store, proposal), proposal.path)
    candidate = replace(candidate, frontmatter=replace(candidate.frontmatter, status=Status.ACTIVE))
    errors = validate_candidate(candidate, context, transcript=None, previous=previous,
                                approved_degraded=proposal.approved_degraded, transcript_checked=True)
    errors += validate_descriptions(candidate, context, proposal.descriptions)
    if errors:
        return journal, None, errors
    approved = prepare(candidate, previous, journal)
    if isinstance(approved, Rejected):
        return journal, None, approved.errors
    return journal, approved, ()


def _remove_legacy(context: Context, proposal: LegacyProposal) -> None:
    for leftover in legacy_pending.leftovers(context.store, proposal):
        context.store.remove(leftover)
    context.store.prune((proposal.path.rsplit('/', 1)[0] + '/.pending',))


def _finish_transfers(context: Context) -> None:
    """A crash after the journal was saved leaves the legacy files; the journal now owns them."""
    unfinished = set(journals.unfinished(context.store))
    for proposal in legacy_pending.find(context.store):
        if proposal.path in unfinished:
            _remove_legacy(context, proposal)
