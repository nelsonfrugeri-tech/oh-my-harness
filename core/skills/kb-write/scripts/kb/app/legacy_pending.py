"""Read-only view of proposals left by the removed pending/approve lifecycle (``.pending/``)."""
import json
import re
from dataclasses import dataclass

from kb.app.catalog import note_path
from kb.app.ports import NoteStorePort

_PENDING_STATUS = re.compile(r'^status:[ \t]*["\']?pending["\']?[ \t]*$', re.MULTILINE)


@dataclass(frozen=True)
class LegacyProposal:
    path: str
    reason: str
    descriptions: tuple[tuple[str, str], ...]
    approved_degraded: bool
    updating: bool
    base_id: str | None
    base_version: int | None
    at: str


def paths(path: str) -> tuple[str, str, str]:
    folder, name = path.rsplit('/', 1)
    return (f'{folder}/.pending/{name}', f'{folder}/.pending/metadata.json',
            f'{folder}/.pending/.receipt.md')


def find(store: NoteStorePort) -> tuple[LegacyProposal, ...]:
    proposals = []
    for file in store.files():
        parts = file.split('/')
        if len(parts) > 3 and parts[-2:] == ['.pending', 'metadata.json']:
            logical = '/'.join(parts[:-2]) + '/' + parts[-3] + '.md'
            if note_path(logical):
                proposals.append(load(store, logical))
    return tuple(proposals)


def load(store: NoteStorePort, path: str) -> LegacyProposal:
    raw = json.loads(store.read_text(paths(path)[1]))
    raw.pop('created_dirs', None)
    raw['descriptions'] = tuple(tuple(item) for item in raw['descriptions'])
    return LegacyProposal(path=path, **raw)


def candidate_text(store: NoteStorePort, proposal: LegacyProposal) -> str:
    """The proposed note with its legacy ``status: pending`` rewritten to active."""
    text = store.read_text(paths(proposal.path)[0] if proposal.updating else proposal.path)
    end = text.find('\n---', 3)
    if end < 0:
        raise ValueError(f'{proposal.path}: legacy proposal has no frontmatter')
    return _PENDING_STATUS.sub('status: active', text[:end], count=1) + text[end:]


def leftovers(store: NoteStorePort, proposal: LegacyProposal) -> tuple[str, ...]:
    candidate, metadata, receipt = paths(proposal.path)
    # A new note's candidate lives at the active path, which publication overwrites in place.
    return ((receipt, candidate, metadata) if proposal.updating else (receipt, metadata))
