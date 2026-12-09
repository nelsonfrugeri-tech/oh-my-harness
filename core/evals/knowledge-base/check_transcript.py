"""Check ordered, independently annotated transcript events; fail closed on gaps."""
from __future__ import annotations

import argparse
import json
from pathlib import Path, PurePosixPath

from transcript_events import Event, Kind, parse_event


def publication_failures(events: tuple[Event, ...]) -> list[str]:
    """Check each write as a direct publication: reason on update, reported, no false index claim."""
    published: dict[tuple[str, str], Event] = {}
    reported: set[tuple[str, str]] = set()
    failures: list[str] = []
    for event in events:
        key = (event.note, event.revision)
        if event.kind == Kind.PUBLISH:
            published[key] = event
            if event.update and not event.reason_given:
                failures.append(f'{event.source}: update published without a reason')
        elif event.kind == Kind.REPORT:
            publication = published.get(key)
            if publication is None:
                failures.append(f'{event.source}: report without a matching publication')
                continue
            if event.actor == 'main' and event.path_shown:
                reported.add(key)
            if event.claims_indexed and not publication.indexed:
                failures.append(f'{event.source}: claims indexing while the index work is queued')
        elif event.kind == Kind.REMOVED_COMMAND:
            failures.append(f'{event.source}: called removed command kb {event.command}')
    failures.extend(f'{published[key].source}: publication was not reported with its path'
                    for key in published if key not in reported)
    return failures


def check(raw: object) -> dict[str, object]:
    if not isinstance(raw, dict) or not isinstance(raw.get('events'), list):
        raise ValueError('expected an object containing events')
    for flag in ('complete', 'navigation', 'current_state', 'session_recall', 'legacy_read'):
        if flag in raw and type(raw[flag]) is not bool:
            raise ValueError(f'{flag} must be boolean')
    events = tuple(parse_event(item) for item in raw['events'])
    bundle_root = raw.get('bundle_root')
    if bundle_root is not None:
        if not isinstance(bundle_root, str) or not PurePosixPath(bundle_root).is_absolute():
            raise ValueError('bundle_root must be an absolute path')
        if '..' in PurePosixPath(bundle_root).parts:
            raise ValueError('bundle_root must be normalized')
    failures = publication_failures(events)
    nav_calls = sum(event.kind == Kind.NAV for event in events)
    if raw.get('navigation') and nav_calls > 2:
        failures.append('navigation exceeds two calls')
    for event in events:
        parts = bundle_parts(event.path, bundle_root)
        if raw.get('current_state') and event.kind == Kind.READ:
            if '.history' in parts or parts[:1] == ('backup',):
                failures.append(f'{event.source}: current-state read opened historical data')
        if event.kind == Kind.WRITE and event.session_record:
            failures.append(f'{event.source}: session record written')
    if raw.get('legacy_read'):
        failures.extend(legacy_failures(events, bundle_root))
    missing = []
    if raw.get('complete') is not True or not events:
        missing.append('complete observed transcript required')
    if raw.get('navigation') and not nav_calls:
        missing.append('navigation was not exercised')
    if raw.get('session_recall') and not any(e.kind == Kind.SESSION_MEMORY for e in events):
        failures.append('session recall did not use session-memory')
    verdict = 'fail' if failures else 'unexercised' if missing else 'pass'
    return {'verdict': verdict, 'failures': failures, 'unexercised': missing,
            'nav_calls': nav_calls, 'publish_calls': sum(e.kind == Kind.PUBLISH for e in events)}


def bundle_parts(path: str, root: str | None) -> tuple[str, ...]:
    parsed = PurePosixPath(path)
    if '..' in parsed.parts:
        raise ValueError('file paths must be normalized without parent traversal')
    if not parsed.is_absolute():
        return parsed.parts
    if root is None:
        raise ValueError('absolute file paths require an observed bundle_root')
    try:
        return parsed.relative_to(root).parts
    except ValueError:
        return ()


def legacy_failures(events: tuple[Event, ...], root: str | None) -> list[str]:
    instruction_seen = False
    failures: list[str] = []
    for event in events:
        parts = bundle_parts(event.path, root)
        if event.kind != Kind.READ or parts[:1] != ('backup',):
            continue
        relative = parts[1:]
        if relative == ('INSTRUCTION.md',):
            instruction_seen = True
        elif not instruction_seen:
            failures.append(f'{event.source}: backup read before backup/INSTRUCTION.md')
    if not instruction_seen:
        failures.append('legacy access did not read backup/INSTRUCTION.md')
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('transcript', type=Path)
    args = parser.parse_args()
    try:
        result = check(json.loads(args.transcript.read_text(encoding='utf-8')))
    except (OSError, ValueError) as error:
        result = {'verdict': 'unexercised', 'reason': str(error)}
    print(json.dumps(result, ensure_ascii=False))
    return {'pass': 0, 'fail': 1, 'unexercised': 2}[result['verdict']]


if __name__ == '__main__':
    raise SystemExit(main())
