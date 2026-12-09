import json
import os
from pathlib import Path

from kb.app.errors import EnvironmentFailure
from kb.adapters.paths import resolve

from kb.adapters.clock import SystemClock
from kb.adapters.filesystem import FileNoteStore
from kb.app.context import Context


def build_context(args) -> Context:
    root = resolve('OMH_KB_ROOT', args.root)
    machine_id = ''
    if args.command not in {'backup', 'search'}:
        identity = Path(args.identity) if args.identity else resolve('OMH_KB_RUNTIME') / 'identity.json'
        try:
            identity_data = json.loads(identity.read_text())
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise EnvironmentFailure('Machine identity is not valid JSON') from error
        if not isinstance(identity_data, dict):
            raise EnvironmentFailure('Machine identity must be an object')
        machine_id = identity_data.get('id', identity_data.get('machine_id', ''))
        if not machine_id:
            raise EnvironmentFailure('Machine identity has no id')
    index, embedder, unavailable = None, None, None
    if args.command == 'backup':
        index, embedder = _search_backend(args, ensure=False)
    elif args.command == 'search':
        index, embedder = _search_backend(args, ensure=True)
    elif args.command in SEARCH_OPTIONAL and getattr(args, 'apply', True):
        try:
            index, embedder = _search_backend(args, ensure=True)
        except (OSError, RuntimeError, ImportError) as error:
            # Disk stays the source of truth: notes are published and their indexing is queued.
            unavailable = f'Search index unavailable: {type(error).__name__}: {error}'
    return Context(FileNoteStore(root), SystemClock(), machine_id, index, embedder, unavailable)


SEARCH_OPTIONAL = frozenset({'write', 'repair', 'sync', 'migrate-pending'})


def _search_backend(args, *, ensure: bool):
    from kb.adapters.qdrant import QdrantIndex
    from kb.adapters.embedder import BgeM3Embedder
    index = QdrantIndex(args.qdrant_url or os.environ.get('OMH_KB_QDRANT_URL', 'http://127.0.0.1:6333'),
                        collection=args.collection or os.environ.get('OMH_KB_COLLECTION', 'knowledge-base'))
    if ensure:
        index.ensure_collection()
    return index, BgeM3Embedder()
