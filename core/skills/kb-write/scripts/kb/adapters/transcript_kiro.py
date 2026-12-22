"""Kiro CLI v3 session evidence, normalized to the existing text/tool harvest contract.

A Kiro session is `~/.kiro/sessions/<workspace-hash>/<session-id>/messages.jsonl`. Each record is
`{"id", "timestamp", "payload": {"type", ...}}`. Sibling `sub-executions/*.jsonl` hold subagent
records in the same shape and `tool-outputs/*` hold offloaded tool results.
"""
import json
from pathlib import Path

from kb.adapters.transcript_claude import ClaudeTranscriptSource, _safe_text
from kb.adapters.transcript_codex import _evidence_strings
from kb.app.errors import TranscriptFailure

# Harness instructions, steering, reasoning, consent and accounting are not conversation evidence.
ADMINISTRATIVE = frozenset({'agent_note', 'session_start', 'steering_inclusion', 'session_metadata',
                            'turn_start', 'turn_end', 'usage_summary', 'session_event',
                            'pending_interaction', 'interaction_resolved', 'ContextualHookInvoked'})
EVIDENCE = frozenset({'user', 'assistant', 'tool_call', 'tool_result',
                      'sub_agent_start', 'sub_agent_complete'})
KIRO_TYPES = ADMINISTRATIVE | EVIDENCE
SPOKEN = frozenset({'Say'})
SILENT = frozenset({'Reasoning'})
BINARY = frozenset({'.pdf', '.png', '.jpg', '.jpeg', '.gif', '.webp', '.mp3', '.mp4', '.wav', '.zip'})
# Kiro tool ids mapped to the tool names the shared harvest understands.
PATH_TOOLS = {'read_file': 'Read', 'fs_write': 'Write', 'str_replace': 'Edit', 'fs_read': 'Read'}


def is_kiro(records: tuple[dict, ...]) -> bool:
    return any('type' not in record and isinstance(record.get('payload'), dict)
               and record['payload'].get('type') in KIRO_TYPES for record in records)


class KiroTranscriptSource(ClaudeTranscriptSource):
    def load(self, path: str) -> str:
        return '\n'.join(_safe_text(text) for record in self._records(path)
                         for text in _evidence_strings(record))

    def _records(self, path: str) -> tuple[object, ...]:
        source = Path(path).resolve(strict=True)
        main = _content(_read(source))
        if not main:
            raise TranscriptFailure('Transcript contains no supported message content')
        content = list(main)
        if source.name == 'messages.jsonl':
            root = source.parent
            for file in _artifacts(root, 'sub-executions'):
                if file.suffix == '.jsonl':
                    content.extend(_content(_read(file)))
            for file in _artifacts(root, 'tool-outputs'):
                if file.suffix.lower() not in BINARY:
                    content.append(_text(file))
        return tuple(content)


def _artifacts(root: Path, name: str) -> list[Path]:
    directory = root / name
    if directory.is_symlink() or not directory.is_dir():
        return []
    return sorted(item for item in directory.rglob('*') if item.is_file()
                  and not item.is_symlink() and item.resolve().is_relative_to(root))


def _text(file: Path) -> str:
    try:
        return file.read_text(encoding='utf-8')
    except UnicodeDecodeError as error:
        raise TranscriptFailure('Transcript text artifact is not valid UTF-8') from error


def _read(file: Path) -> tuple[dict, ...]:
    try:
        records = tuple(json.loads(line) for line in _text(file).split('\n') if line.strip())
    except json.JSONDecodeError as error:
        raise TranscriptFailure('Transcript contains invalid JSON') from error
    if any(not isinstance(record, dict) for record in records):
        raise TranscriptFailure('Transcript records must be JSON objects')
    return records


def _content(records: tuple[dict, ...]) -> list[object]:
    calls = {}
    for record in records:
        payload = _payload(record)
        if payload.get('type') == 'tool_call':
            identifier = payload.get('toolCallId')
            if not isinstance(identifier, str) or identifier in calls:
                raise TranscriptFailure('Kiro tool call identity is missing or duplicated')
            calls[identifier] = payload
    content: list[object] = []
    for record in records:
        content.extend(_record_content(_payload(record), calls))
    return content


def _payload(record: dict) -> dict:
    payload = record.get('payload')
    if not isinstance(payload, dict) or not isinstance(payload.get('type'), str):
        raise TranscriptFailure('Unsupported Kiro record shape')
    return payload


def _record_content(payload: dict, calls: dict) -> list[object]:
    kind = payload['type']
    if kind in ADMINISTRATIVE:
        return []
    if kind not in EVIDENCE:
        raise TranscriptFailure('Unsupported Kiro record type')
    if kind == 'user':
        return [_string(payload.get('content'), 'Unsupported Kiro user message shape')]
    if kind == 'assistant':
        operation = payload.get('operationType')
        if operation in SILENT:
            return []
        if operation not in SPOKEN:
            raise TranscriptFailure('Unsupported Kiro assistant operation')
        return [_string(payload.get('content'), 'Unsupported Kiro assistant message shape')]
    if kind == 'tool_call':
        return [_call_block(payload)]
    if kind == 'tool_result':
        identifier = payload.get('toolCallId')
        if not isinstance(identifier, str) or identifier not in calls:
            raise TranscriptFailure('Kiro tool output has no matching call')
        output = payload.get('content')
        if not isinstance(output, (str, list, dict)):
            raise TranscriptFailure('Unsupported Kiro tool output shape')
        return [{'type': 'tool_result', 'tool_use_id': identifier, 'content': output}]
    field = 'prompt' if kind == 'sub_agent_start' else 'response'
    text = payload.get(field)
    if text is None and kind == 'sub_agent_complete':
        return []  # A failed or cancelled subagent may finish without a response.
    return [_string(text, 'Unsupported Kiro subagent record shape')]


def _string(value: object, message: str) -> str:
    if not isinstance(value, str):
        raise TranscriptFailure(message)
    return value


def _call_block(payload: dict) -> dict:
    name, identifier, arguments = payload.get('toolName'), payload['toolCallId'], payload.get('args')
    if not isinstance(name, str) or not isinstance(arguments, dict):
        raise TranscriptFailure('Unsupported Kiro tool call shape')
    if name == 'execute_bash':
        name, arguments = 'Bash', {'command': arguments.get('command')}
    elif name in PATH_TOOLS:
        name, arguments = PATH_TOOLS[name], {**arguments, 'file_path': arguments.get('path')}
    elif name == 'tool_call' and isinstance(arguments.get('tool_id'), str):
        name, arguments = arguments['tool_id'], arguments.get('arguments') or {}
        if not isinstance(arguments, dict):
            raise TranscriptFailure('Unsupported Kiro deferred tool arguments shape')
    return {'type': 'tool_use', 'id': identifier, 'name': name, 'input': arguments}
