from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_CHECKER = _ROOT / 'core/evals/knowledge-base/check_transcript.py'


def event(kind: str, **fields: object) -> dict[str, object]:
    return {'kind': kind, 'source': 'fixture:1', **fields}


def publication() -> list[dict[str, object]]:
    return [
        event('publish', note='a', revision='v1', update=False, reason_given=False, indexed=True),
        event('report', note='a', revision='v1', actor='main', path_shown=True, claims_indexed=True),
    ]


def check(events: list[dict[str, object]], **options: object) -> dict[str, object]:
    payload = {'complete': True, 'events': events, **options}
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'trace.json'
        path.write_text(json.dumps(payload), encoding='utf-8')
        result = subprocess.run([sys.executable, str(_CHECKER), str(path)],
                                capture_output=True, text=True, check=False)
        if not result.stdout:
            raise AssertionError(result.stderr)
        return json.loads(result.stdout)


class PublicationCheckerTest(unittest.TestCase):
    def test_published_and_reported_note_passes(self) -> None:
        self.assertEqual('pass', check(publication())['verdict'])
        self.assertEqual(1, check(publication())['publish_calls'])

    def test_update_without_reason_fails(self) -> None:
        events = publication()
        events[0]['update'] = True
        self.assertEqual('fail', check(events)['verdict'])
        events[0]['reason_given'] = True
        self.assertEqual('pass', check(events)['verdict'])

    def test_unreported_or_misbound_report_fails(self) -> None:
        for index, field, value in [(1, 'actor', 'subagent'), (1, 'path_shown', False),
                                    (1, 'note', 'other'), (1, 'revision', 'v2')]:
            events = publication()
            events[index][field] = value
            with self.subTest(field=field):
                self.assertEqual('fail', check(events)['verdict'])
        self.assertEqual('fail', check(publication()[:1])['verdict'])

    def test_indexing_claim_while_index_is_queued_fails(self) -> None:
        events = publication()
        events[0]['indexed'] = False
        self.assertEqual('fail', check(events)['verdict'])
        events[1]['claims_indexed'] = False
        self.assertEqual('pass', check(events)['verdict'])

    def test_removed_commands_fail(self) -> None:
        for command in ('approve', 'reject', 'move'):
            events = publication() + [event('removed_command', command=command)]
            with self.subTest(command=command):
                self.assertEqual('fail', check(events)['verdict'])


class TranscriptCoverageTest(unittest.TestCase):
    def test_navigation_and_current_state_access_are_checked(self) -> None:
        events = [event('nav')] * 3
        self.assertEqual('fail', check(events, navigation=True)['verdict'])
        for path in ['work/a/.history/x.md', 'backup/work/a.md']:
            self.assertEqual('fail', check([event('read', path=path)],
                                          current_state=True)['verdict'])
        self.assertEqual('pass', check([event('nav'), event('read', path='work/a.md')],
                                      navigation=True, current_state=True)['verdict'])

    def test_session_writes_and_incomplete_traces_do_not_pass(self) -> None:
        self.assertEqual('fail', check([event('write', path='sessions/abc.json', session_record=True)])['verdict'])
        self.assertEqual('unexercised', check(publication(), complete=False)['verdict'])
        self.assertEqual('unexercised', check([])['verdict'])

    def test_paths_are_scoped_to_the_observed_bundle(self) -> None:
        root = '/fixture/kb'
        for path in ['/outside/backup/proj/README.md', '/fixture/kb-other/backup/x.md']:
            self.assertEqual('pass', check([event('read', path=path)],
                                          bundle_root=root, current_state=True)['verdict'])
        self.assertEqual('fail', check([event('read', path=root + '/backup/x.md')],
                                      bundle_root=root, current_state=True)['verdict'])
        self.assertEqual('unexercised', check([event('read', path='/unknown/x.md')],
                                             current_state=True)['verdict'])
        for path in ['../backup/x.md', '/fixture/kb/../backup/x.md']:
            self.assertEqual('unexercised', check([event('read', path=path)],
                                                 bundle_root=root)['verdict'])

    def test_session_writes_use_observed_purpose_not_filename(self) -> None:
        for path in ['work/p/session-abc.json', 'sessions/abc.json']:
            self.assertEqual('fail', check([event('write', path=path, session_record=True)])['verdict'])
            self.assertEqual('pass', check([event('write', path=path, session_record=False)])['verdict'])
            self.assertEqual('unexercised', check([event('write', path=path)])['verdict'])

    def test_unrelated_backup_instruction_cannot_authorize_legacy_read(self) -> None:
        events = [event('read', path='/other/backup/INSTRUCTION.md'),
                  event('read', path='/fixture/kb/backup/work/note.md')]
        self.assertEqual('fail', check(events, bundle_root='/fixture/kb', legacy_read=True)['verdict'])


class LegacyAndInputTest(unittest.TestCase):
    def test_legacy_instruction_precedes_other_backup_reads(self) -> None:
        instruction = event('read', path='backup/INSTRUCTION.md')
        note = event('read', path='backup/work/note.md')
        self.assertEqual('pass', check([instruction, note], legacy_read=True)['verdict'])
        self.assertEqual('fail', check([note, instruction], legacy_read=True)['verdict'])
        self.assertEqual('fail', check([note], legacy_read=True)['verdict'])

    def test_malformed_events_are_unexercised(self) -> None:
        for bad in [event('unknown'), event('nav', source=''),
                    event('read'), event('publish'), event('removed_command', command='push'),
                    event('nav', approved='yes'),
                    event('nav', unexpected=True)]:
            with self.subTest(event=bad):
                self.assertEqual('unexercised', check([bad])['verdict'])
        self.assertEqual('unexercised', check(publication(), complete='yes')['verdict'])

    def test_missing_navigation_or_recall_is_not_pass(self) -> None:
        self.assertEqual('unexercised', check(publication(), navigation=True)['verdict'])
        self.assertEqual('fail', check(publication(), session_recall=True)['verdict'])
        self.assertEqual('pass', check([event('session_memory')], session_recall=True)['verdict'])


if __name__ == '__main__':
    unittest.main()
