import json
from pathlib import Path

from kb.adapters.markdown import parse_note
from kb.adapters.transcript import TranscriptSource
from kb.app.errors import TranscriptFailure
from kb.app.outcomes import Degraded, Rejected
from kb.note.vocabulary import NoteType


def dispatch(args, context):
    if args.command == 'template':
        from kb.app.template import template
        return template(NoteType(args.type))
    if args.command == 'check':
        from kb.app.check import check
        return check(context)
    if args.command == 'harvest':
        from kb.app.harvest import harvest
        return harvest(TranscriptSource(), args.transcript)
    if args.command in {'write', 'validate'}:
        return _publication(args, context)
    if args.command in {'sync', 'migrate-pending', 'repair'}:
        return _maintenance(args, context)
    if args.command == 'backup':
        from kb.adapters.backup_filesystem import FileBackupStore
        from kb.app.backup import backup
        template = Path(__file__).parent.joinpath('app/assets/backup-instruction.md').read_text()
        return backup(context, FileBackupStore(context.store.root), apply=args.apply,
                      template=template, reason=args.reason, plan=args.plan)
    if args.command == 'search':
        return context.index.search(context.embedder.embed(args.query), json.loads(args.filters),
                                    include_history=args.history, include_legacy=args.legacy)
    return _navigation(args, context)


def _publication(args, context):
    transcript = None
    if args.transcript:
        try:
            transcript = TranscriptSource().load(args.transcript)
        except (OSError, ValueError) as error:
            if not args.approved_degraded:
                reason = str(error) if isinstance(error, TranscriptFailure) else type(error).__name__
                return Degraded('Transcript evidence unavailable: ' + reason)
            transcript = None
    note = parse_note(Path(args.file).read_text(), args.path)
    if args.command == 'write':
        from kb.app.write import write
        return write(note, context, transcript=transcript, reason=args.reason,
                     descriptions=_descriptions(args.description),
                     approved_degraded=args.approved_degraded)
    from kb.app.validation import validate_candidate
    previous = context.store.read(args.path) if context.store.exists(args.path) else None
    errors = validate_candidate(note, context, transcript=transcript, previous=previous,
                                approved_degraded=args.approved_degraded)
    return Rejected(errors) if errors else {'status': 'Valid', 'path': args.path}


def _navigation(args, context):
    from kb.app.navigate import navigate
    return navigate(args.path, context)


def _maintenance(args, context):
    from kb.app import index_sync, legacy_pending
    if args.command == 'migrate-pending':
        from kb.app.migrate import migrate_pending
        return migrate_pending(context, apply=args.apply)
    if legacy_pending.find(context.store):
        from kb.app.write import LEGACY_PENDING
        return Rejected((LEGACY_PENDING,))
    if args.command == 'sync':
        from kb.app.sync import sync
        return sync(context)
    from kb.app.repair import repair
    repair(context, context.store.read(args.path), _descriptions(args.description))
    drained = index_sync.drain(context)
    return {'status': 'Repaired', 'path': args.path, 'index_queue': drained.remaining,
            'index_error': drained.error}


def _descriptions(values):
    entries = []
    for value in values:
        path, separator, description = value.partition('=')
        if not separator or not description.strip():
            raise ValueError('Descriptions use path=description')
        entries.append((path, description))
    return tuple(entries)
