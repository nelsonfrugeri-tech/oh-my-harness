import re
from dataclasses import replace

from kb.app import journal
from kb.app.catalog import published
from kb.app.context import Context
from kb.note.graph import derive_children, mirror_related
from kb.note.index_page import IndexEntry, render_index, render_root_index
from kb.note.model import Note
from kb.app.repair_queue import resume_repairs, save_repairs


def repair(context: Context, source: Note, descriptions: tuple[tuple[str, str], ...], *,
           publishing: bool = False) -> None:
    own = source.path.relative_path if publishing else None
    unfinished = [path for path in journal.unfinished(context.store) if path != own]
    if unfinished:
        raise RuntimeError(f'Finish the interrupted publication first (kb sync): {unfinished[0]}')
    resume_repairs(context)
    notes = published(context.store)
    changes = []
    for note in mirror_related(source, notes):
        children = derive_children(note.path.relative_path, notes)
        updated = replace(note, frontmatter=replace(note.frontmatter, children=children))
        if updated != context.store.read(note.path.relative_path):
            changes.append(updated)
    save_repairs(context, tuple(changes))
    resume_repairs(context)
    _indexes(context, source, dict(descriptions))


def _indexes(context: Context, source: Note, descriptions: dict[str, str]) -> None:
    scope = source.path.scope.value
    domain = source.path.domain
    domain_path = f'{scope}/{domain}'
    entries = _existing(context, domain_path + '/index.md')
    for depth in range(1, len(source.path.entities) + 1):
        entity = source.path.entities[:depth]
        key = domain_path + '/' + '/'.join(entity)
        if entity not in entries:
            if key not in descriptions:
                raise ValueError(f'Approved entity description required: {key}')
            entries[entity] = descriptions[key]
    context.store.write_text(domain_path + '/index.md', render_index(tuple(
        IndexEntry(path, description) for path, description in entries.items())))
    scopes = _existing(context, scope + '/index.md')
    if (domain,) not in scopes:
        if domain_path not in descriptions:
            raise ValueError(f'Approved domain description required: {domain_path}')
        scopes[(domain,)] = descriptions[domain_path]
    context.store.write_text(scope + '/index.md', render_index(tuple(
        IndexEntry(path, description) for path, description in scopes.items())))
    write_root_index(context)


ROOT_DESCRIPTIONS = {
    'work': 'Conhecimento profissional: domínios de trabalho, projetos e carreira.',
    'person': 'Conhecimento pessoal: domínios da vida fora do trabalho.',
    'backup': 'Modelo antigo de notas, somente leitura; leia backup/INSTRUCTION.md antes de abrir.',
}
UNDESCRIBED = 'Diretório raiz sem descrição registrada.'


def write_root_index(context: Context) -> None:
    """List every visible top-level directory, keeping the root preamble and known descriptions."""
    existing = _existing(context, 'index.md')
    preamble = ''
    if context.store.exists('index.md'):
        preamble = re.sub(r'^[ \t]*- \[[^\]]+\]\([^)]+\) — .+$\n?', '',
                          context.store.read_text('index.md'), flags=re.MULTILINE)
    roots = [path for path in context.store.directories() if '/' not in path and not path.startswith('.')]
    entries = tuple(IndexEntry((name,), existing.get((name,), ROOT_DESCRIPTIONS.get(name, UNDESCRIBED)))
                    for name in roots)
    context.store.write_text('index.md', render_root_index(preamble, entries))


def _existing(context: Context, path: str) -> dict[tuple[str, ...], str]:
    if not context.store.exists(path):
        return {}
    text = context.store.read_text(path)
    return {tuple(target.rstrip('/').split('/')): description
            for target, description in re.findall(r'^\s*- \[[^\]]+\]\(([^)]+)\) — (.+)$',
                                                   text, re.MULTILINE)}
