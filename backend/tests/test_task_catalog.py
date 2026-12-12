import http.client
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from inner_harness.errors import BackendError
from inner_harness.http_server import make_server
from inner_harness.service import AgentService


class WaitingModel:
    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()

    def complete(self, messages, tools, cancel):
        self.entered.set()
        while not self.release.wait(.01) and not cancel.is_set():
            pass
        return {'role': 'assistant', 'content': 'done'}


class CatalogFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / 'sessions'
        self.workspace = Path(self.temp.name).resolve() / 'working'
        self.workspace.mkdir()
        self.model = WaitingModel()
        self.service = AgentService({}, self.root, model=self.model)
        self.addCleanup(self.service.close)

    def listing(self, **options):
        self.assertTrue(callable(getattr(self.service, 'list_sessions', None)),
                        'The task catalog must list persisted sessions without opening journals')
        return self.service.list_sessions(**options)

    def create(self):
        return self.service.create_session(str(self.workspace))['sessionId']

    def fixture(self, number, prompt='legacy request', state='completed', updated='2026-01-02T00:00:00.000Z'):
        sid = '%032x' % number
        directory = self.root / sid
        directory.mkdir()
        (directory / 'session.json').write_text(json.dumps({
            'schemaVersion': 1, 'sessionId': sid, 'workspace': str(self.workspace)}), encoding='utf-8')
        events = [
            {'seq': 1, 'sessionId': sid, 'type': 'turn.queued',
             'at': '2026-01-01T00:00:00.000Z', 'data': {'turnId': 't1', 'text': prompt}},
            {'seq': 2, 'sessionId': sid, 'type': 'message',
             'at': '2026-01-01T00:00:01.000Z', 'data': {'turnId': 't1', 'message': {'role': 'user', 'content': prompt}}}]
        if state:
            events.append({'seq': 3, 'sessionId': sid, 'type': 'turn.end',
                           'at': updated, 'data': {'turnId': 't1', 'state': state}})
        (directory / 'events.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in events), encoding='utf-8')
        return sid

    def idle(self, sid):
        for _ in range(200):
            status = self.service.status(sid)
            if not status['busy']:
                return status
            time.sleep(.01)
        self.fail('Task did not finish')


class CatalogTests(CatalogFixture):
    def test_foreign_writer_cannot_be_renamed_or_archived_by_another_service(self):
        sid = self.create()
        self.service.submit(sid, 'keep running')
        self.assertTrue(self.model.entered.wait(1))
        other = AgentService({}, self.root, model=self.model)
        self.addCleanup(other.close)
        try:
            with self.assertRaises(BackendError) as failure:
                other.update_metadata(sid, {'archived': True, 'title': 'foreign rename'})
            self.assertEqual(failure.exception.kind, 'session_busy')
            current = self.service.status(sid)
            self.assertFalse(current['archived'])
            self.assertEqual(current['title'], 'keep running')
        finally:
            self.model.release.set()
        self.idle(sid)
        self.service.close()
        self.assertEqual(other.update_metadata(sid, {'title': 'owner released'})['title'], 'owner released')

    def test_new_and_first_accepted_prompt_have_readable_persistent_summaries(self):
        sid = self.create()
        row = self.listing()['sessions'][0]
        self.assertEqual(row['title'], '新任务')
        self.assertEqual((row['pinned'], row['archived'], row['preview']), (False, False, ''))
        self.service.submit(sid, '  Prepare\n the quarterly report  ')
        self.assertTrue(self.model.entered.wait(1))
        row = self.listing()['sessions'][0]
        self.assertEqual(row['title'], 'Prepare the quarterly report')
        self.assertEqual(row['preview'], 'Prepare the quarterly report')
        self.assertEqual((row['state'], row['busy']), ('running', True))
        self.model.release.set()
        self.idle(sid)
        self.service.submit(sid, 'Another request')
        self.idle(sid)
        self.assertEqual(self.service.status(sid)['title'], 'Prepare the quarterly report')
        self.service.close()
        self.service = AgentService({}, self.root, model=self.model)
        self.addCleanup(self.service.close)
        self.assertEqual(self.listing()['sessions'][0]['title'], 'Prepare the quarterly report')

    def test_title_limit_manual_override_and_rejected_prompt_do_not_change_identity(self):
        sid = self.create()
        self.listing()
        with self.assertRaises(BackendError):
            self.service.submit(sid, '  ')
        self.assertEqual(self.service.status(sid)['title'], '新任务')
        self.service.update_metadata(sid, {'title': 'Chosen before sending'})
        self.model.release.set()
        self.service.submit(sid, 'x' * 200)
        self.idle(sid)
        row = self.service.status(sid)
        self.assertEqual((row['sessionId'], row['title'], row['preview']), (sid, 'Chosen before sending', 'x' * 160))
        other = self.create()
        self.service.submit(other, 'y' * 200)
        self.idle(other)
        self.assertEqual(self.service.status(other)['title'], 'y' * 48)

    def test_legacy_first_physical_prompt_and_interrupted_state_never_recover_on_listing(self):
        sid = self.fixture(1, '  oldest queued\n request ', state=None)
        path = self.root / sid / 'events.jsonl'
        before = path.read_bytes()
        files = set(p.name for p in path.parent.iterdir())
        row = self.listing()['sessions'][0]
        self.assertEqual((row['title'], row['state'], row['busy']), ('oldest queued request', 'interrupted', False))
        self.assertEqual(row['createdAt'], '2026-01-01T00:00:00.000Z')
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(set(p.name for p in path.parent.iterdir()), files)
        self.assertEqual(self.listing()['sessions'][0], row)

    def test_manual_title_pin_archive_survive_reload_and_archive_blocks_direct_submit(self):
        sid = self.create()
        self.listing()
        summary = self.service.update_metadata(sid, {'title': '  Human title  ', 'pinned': True, 'archived': True})
        self.assertEqual(summary['sessionId'], sid)
        self.assertEqual((summary['title'], summary['pinned'], summary['archived']), ('Human title', True, True))
        self.assertEqual(self.listing()['total'], 0)
        self.assertEqual(self.listing(view='archived')['total'], 1)
        for loaded in (True, False):
            if not loaded:
                self.service.close()
                self.service = AgentService({}, self.root, model=self.model)
                self.addCleanup(self.service.close)
            with self.assertRaises(BackendError) as failure:
                self.service.submit(sid, 'must not run')
            self.assertEqual((failure.exception.kind, failure.exception.status), ('session_archived', 409))
        restored = self.service.update_metadata(sid, {'archived': False})
        self.assertTrue(restored['pinned'])
        self.assertEqual(self.service.status(sid)['title'], 'Human title')
        self.assertEqual(json.loads((self.root / sid / 'session.json').read_text(encoding='utf-8'))['workspace'], str(self.workspace))

    def test_busy_task_rejects_every_metadata_change(self):
        sid = self.create()
        self.listing()
        self.service.submit(sid, 'running')
        self.assertTrue(self.model.entered.wait(1))
        for payload in ({'title': 'rename'}, {'pinned': True}, {'archived': True}):
            with self.assertRaises(BackendError) as failure:
                self.service.update_metadata(sid, payload)
            self.assertEqual((failure.exception.kind, failure.exception.status), ('session_busy', 409))

    def test_live_summary_never_mislabels_an_in_progress_journal_write_as_corrupt(self):
        sid = self.create()
        self.listing()
        self.service.submit(sid, 'live title')
        self.assertTrue(self.model.entered.wait(1))
        halfway, finish_write = threading.Event(), threading.Event()
        journal = self.service._sessions[sid]['journal']
        original = journal._output

        class SplitWrite:
            def __getattr__(self, name):
                return getattr(original, name)

            def write(self, data):
                size = len(data) // 2
                original.write(data[:size])
                original.flush()
                halfway.set()
                finish_write.wait(2)
                original.write(data[size:])
                return len(data)

        journal._output = SplitWrite()
        writer = threading.Thread(target=lambda: journal.append('diagnostic', {'message': 'still writing'}))
        writer.start()
        try:
            self.assertTrue(halfway.wait(1))
            with self.assertRaises(BackendError) as duplicate:
                self.service.submit(sid, 'must not read a partial live journal')
            self.assertEqual(duplicate.exception.kind, 'session_busy')
            result = []
            reader = threading.Thread(target=lambda: result.append(self.listing()))
            reader.start()
            time.sleep(.05)
            finish_write.set()
            reader.join(3)
            self.assertFalse(reader.is_alive())
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]['warnings'], [])
            self.assertFalse(result[0]['sessions'][0].get('readOnly', False))
            self.assertEqual(result[0]['sessions'][0]['title'], 'live title')
        finally:
            finish_write.set()
            writer.join(3)
            journal._output = original

    def test_metadata_rejects_unknown_empty_and_ambiguous_types(self):
        sid = self.create()
        self.listing()
        for payload in ({}, [], None, {'bad': True}, {'title': ''}, {'title': '  '},
                        {'title': 'x' * 81}, {'title': 'bad\nname'}, {'title': 'bad\x7fname'},
                        {'title': False}, {'pinned': 1}, {'archived': 'true'}):
            with self.subTest(payload=payload), self.assertRaises(BackendError) as failure:
                self.service.update_metadata(sid, payload)
            self.assertEqual(failure.exception.status, 400)

    def test_sorting_pagination_and_summary_search_include_full_history(self):
        first = self.fixture(1, 'Original alpha request', updated='2026-01-02T00:00:00.000Z')
        second = self.fixture(2, 'Beta request', updated='2026-01-03T00:00:00.000Z')
        third = self.fixture(3, 'Gamma request', updated='2026-01-03T00:00:00.000Z')
        page = self.listing(limit=2)
        self.assertEqual([s['sessionId'] for s in page['sessions']], [second, third])
        self.assertEqual((page['total'], page['nextOffset']), (3, 2))
        self.assertEqual([s['sessionId'] for s in self.listing(offset=2, limit=2)['sessions']], [first])
        self.assertIsNone(self.listing(offset=2, limit=2)['nextOffset'])
        self.assertEqual(self.listing(offset=9)['sessions'], [])
        self.service.update_metadata(first, {'title': 'Renamed', 'pinned': True})
        self.assertEqual(self.listing()['sessions'][0]['sessionId'], first)
        self.assertEqual([s['sessionId'] for s in self.listing(q='ALPHA')['sessions']], [first])
        self.assertEqual(self.listing(q='working')['total'], 3)
        self.assertEqual(self.listing(q='renamed')['total'], 1)

    def test_query_validation_is_shared_by_non_http_callers(self):
        self.listing()
        for options in ({'view': 'deleted'}, {'q': 'x' * 201}, {'q': False},
                        {'offset': -1}, {'offset': True}, {'limit': 0}, {'limit': 101}, {'limit': '2'}):
            with self.subTest(options=options), self.assertRaises(BackendError) as failure:
                self.service.list_sessions(**options)
            self.assertEqual(failure.exception.status, 400)

    def test_more_than_32_tasks_remain_openable_and_busy_task_survives_eviction(self):
        first = self.create()
        self.service.submit(first, 'keep running')
        self.assertTrue(self.model.entered.wait(1))
        ids = [first] + [self.create() for _ in range(36)]
        self.assertEqual(self.listing()['total'], 37)
        self.assertTrue(self.service.status(first)['busy'])
        for sid in ids[1:]:
            self.assertEqual(self.service.status(sid)['sessionId'], sid)
        self.assertTrue(self.service.status(first)['busy'])
        self.model.release.set()
        self.assertEqual(self.idle(first)['state'], 'completed')

    def test_eviction_releases_oldest_idle_writer_and_preserves_recently_opened_task(self):
        self.listing()
        ids = [self.create() for _ in range(32)]
        self.service.status(ids[0])
        self.create()
        other = AgentService({}, self.root, model=self.model)
        self.addCleanup(other.close)
        self.assertEqual(other.status(ids[1])['sessionId'], ids[1])
        with self.assertRaises(BackendError) as failure:
            other.status(ids[0])
        self.assertEqual(failure.exception.kind, 'session_busy')

    def test_failed_atomic_metadata_write_preserves_previous_file_and_reports_error(self):
        sid = self.create()
        self.listing()
        self.service.update_metadata(sid, {'title': 'Original'})
        path = self.root / sid / 'task.json'
        before = path.read_bytes()
        with mock.patch('inner_harness.task_catalog.os.replace', side_effect=OSError('injected atomic publish failure')):
            with self.assertRaises(BackendError) as failure:
                self.service.update_metadata(sid, {'title': 'Replacement'})
        self.assertEqual(failure.exception.kind, 'metadata_io_failed')
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(path.parent.glob('task.*.tmp')), [])
        self.assertEqual(self.service.status(sid)['title'], 'Original')

    def test_corrupt_committed_record_and_task_metadata_are_isolated(self):
        first = self.fixture(1)
        second = self.fixture(2)
        (self.root / first / 'events.jsonl').write_text('{"seq":9}\n', encoding='utf-8')
        (self.root / second / 'task.json').write_text('{"archived":"false"}', encoding='utf-8')
        rows = self.listing()['sessions']
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row['readOnly'] for row in rows))

    def test_catalog_does_not_follow_metadata_or_journal_file_symlinks(self):
        sid = self.fixture(1)
        target = Path(self.temp.name) / 'untouched.json'
        target.write_text('{"title":"external secret"}', encoding='utf-8')
        path = self.root / sid / 'task.json'
        try:
            path.symlink_to(target)
        except OSError:
            self.skipTest('File symlink privilege unavailable')
        self.assertTrue(self.listing()['sessions'][0]['readOnly'])
        with self.assertRaises(BackendError):
            self.service.update_metadata(sid, {'title': 'escape'})
        self.assertEqual(target.read_text(encoding='utf-8'), '{"title":"external secret"}')
        path.unlink()
        journal = self.root / sid / 'events.jsonl'
        journal.unlink()
        journal.symlink_to(target)
        self.assertTrue(self.listing()['sessions'][0]['readOnly'])

    def test_corrupt_task_isolated_and_torn_tail_is_never_rewritten(self):
        good = self.fixture(1)
        bad = self.fixture(2)
        torn = self.fixture(3)
        (self.root / bad / 'session.json').write_text('{broken', encoding='utf-8')
        path = self.root / torn / 'events.jsonl'
        path.write_bytes(path.read_bytes() + b'{torn')
        before = path.read_bytes()
        page = self.listing()
        rows = {s['sessionId']: s for s in page['sessions']}
        self.assertFalse(rows[good].get('readOnly', False))
        self.assertTrue(rows[bad]['readOnly'])
        self.assertTrue(rows[torn]['readOnly'])
        self.assertEqual(len(page['warnings']), 2)
        self.assertEqual(path.read_bytes(), before)
        with self.assertRaises(BackendError):
            self.service.update_metadata(torn, {'title': 'unsafe'})

    def test_task_directory_link_is_rejected_without_reading_or_writing_target(self):
        outside = Path(self.temp.name) / 'outside'
        outside.mkdir()
        sid = '%032x' % 9
        (outside / 'session.json').write_text(json.dumps({'sessionId': sid}), encoding='utf-8')
        link = self.root / sid
        if os.name == 'nt':
            result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(outside)],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if result.returncode:
                self.skipTest('Directory junction unavailable on this filesystem')
            self.addCleanup(lambda: os.rmdir(str(link)) if link.exists() else None)
        else:
            link.symlink_to(outside, target_is_directory=True)
        before = (outside / 'session.json').read_bytes()
        row = self.listing()['sessions'][0]
        self.assertTrue(row['readOnly'])
        self.assertEqual(row['preview'], '')
        with self.assertRaises(BackendError):
            self.service.update_metadata(sid, {'title': 'escape'})
        with self.assertRaises(BackendError):
            self.service.status(sid)
        self.assertEqual((outside / 'session.json').read_bytes(), before)
        self.assertFalse((outside / 'task.json').exists())

    def test_storage_root_cannot_traverse_a_linked_parent(self):
        outside = Path(self.temp.name) / 'external-storage'
        outside.mkdir()
        link = Path(self.temp.name) / 'storage-alias'
        if os.name == 'nt':
            result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(outside)],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if result.returncode:
                self.skipTest('Directory junction unavailable on this filesystem')
            self.addCleanup(lambda: os.rmdir(str(link)) if link.exists() else None)
        else:
            link.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(BackendError) as failure:
            AgentService({}, link / 'sessions', model=self.model)
        self.assertEqual(failure.exception.kind, 'invalid_storage')
        self.assertFalse((outside / 'sessions').exists())


class CatalogHttpTests(CatalogFixture):
    def setUp(self):
        super().setUp()
        self.server = make_server(self.service, 'catalog-test-token')
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def request(self, method, path, body=None, token='catalog-test-token'):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        headers = {'Authorization': 'Bearer ' + token}
        if isinstance(body, dict):
            body = json.dumps(body).encode('utf-8')
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        status, payload = response.status, json.loads(response.read())
        connection.close()
        return status, payload

    def test_http_list_and_metadata_use_existing_authentication(self):
        sid = self.create()
        self.assertEqual(self.request('GET', '/v1/sessions', token='wrong')[0], 401)
        status, page = self.request('GET', '/v1/sessions?view=active&limit=1&offset=0&q=')
        self.assertEqual(status, 200)
        self.assertEqual((page['total'], page['sessions'][0]['sessionId'], page['nextOffset']), (1, sid, None))
        route = '/v1/sessions/' + sid + '/metadata'
        self.assertEqual(self.request('POST', route, {'pinned': True}, token='wrong')[0], 401)
        status, row = self.request('POST', route, {'title': 'Readable', 'archived': True})
        self.assertEqual((status, row['title'], row['archived']), (200, 'Readable', True))
        self.assertEqual(self.request('GET', '/v1/sessions')[1]['total'], 0)
        self.assertEqual(self.request('GET', '/v1/sessions?view=archived')[1]['total'], 1)
        self.assertEqual(self.request('POST', '/v1/sessions/' + sid + '/messages', {'text': 'blocked'})[0], 409)

    def test_http_catalog_rejects_unknown_duplicate_or_invalid_queries(self):
        for query in ('view=all&view=active', 'q=x&q=y', 'offset=0&offset=1', 'limit=1&limit=2',
                      'unknown=x', 'view=bad', 'offset=-1', 'offset=1.0', 'limit=0', 'limit=101',
                      'q=' + 'a' * 201):
            with self.subTest(query=query):
                self.assertEqual(self.request('GET', '/v1/sessions?' + query)[0], 400)
        sid = self.create()
        self.assertEqual(self.request('POST', '/v1/sessions/' + sid + '/metadata',
                                      b'{"title":"a","title":"b"}')[0], 400)

    def test_corrupt_escaped_unicode_is_isolated_before_http_serialization(self):
        good = self.fixture(1)
        workspace_bad = self.fixture(2)
        state_bad = self.fixture(3)
        path = self.root / workspace_bad / 'session.json'
        metadata = json.loads(path.read_text(encoding='utf-8'))
        metadata['workspace'] = str(self.workspace) + '/\ud800'
        path.write_text(json.dumps(metadata), encoding='utf-8')
        path = self.root / state_bad / 'events.jsonl'
        events = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
        events[-1]['data']['state'] = '\ud800'
        path.write_text(''.join(json.dumps(event) + '\n' for event in events), encoding='utf-8')
        status, page = self.request('GET', '/v1/sessions')
        self.assertEqual(status, 200)
        rows = {row['sessionId']: row for row in page['sessions']}
        self.assertFalse(rows[good].get('readOnly', False))
        self.assertTrue(rows[workspace_bad]['readOnly'])
        self.assertTrue(rows[state_bad]['readOnly'])


if __name__ == '__main__':
    unittest.main()
