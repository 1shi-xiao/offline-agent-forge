"""Persistent, workspace-scoped facts and notes in the bundled SQLite runtime."""
import hashlib
import json
import os
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path

from .errors import BackendError
from .task_catalog import check_storage_path, utc_now


MAX_RECORDS = 1000
MAX_TOTAL_RECORDS = 10000
MAX_CONTENT = 16384
MAX_RESULT_BYTES = 24576


def _text(value, maximum, label, allow_empty=False):
    if (not isinstance(value, str) or (not allow_empty and not value.strip())
            or '\x00' in value or len(value.encode('utf-8')) > maximum):
        raise BackendError('invalid_knowledge', 'Invalid ' + label)
    return value.strip()


class KnowledgeStore:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()

    @staticmethod
    def scope(workspace):
        workspace = Path(workspace).resolve()
        check_storage_path(workspace)
        return hashlib.sha256(os.path.normcase(str(workspace)).encode('utf-8')).hexdigest()

    @contextmanager
    def _database(self):
        with self.lock:
            connection = None
            try:
                for suffix in ('', '-journal', '-wal', '-shm'):
                    check_storage_path(self.path.with_name(self.path.name + suffix))
                connection = sqlite3.connect(str(self.path), timeout=2)
                connection.row_factory = sqlite3.Row
                with connection:
                    connection.execute("""CREATE TABLE IF NOT EXISTS knowledge (
                        id TEXT PRIMARY KEY, scope TEXT NOT NULL, kind TEXT NOT NULL,
                        title TEXT NOT NULL, summary TEXT NOT NULL, content TEXT NOT NULL,
                        created TEXT NOT NULL, updated TEXT NOT NULL, source TEXT NOT NULL)""")
                    connection.execute('CREATE INDEX IF NOT EXISTS knowledge_scope ON knowledge(scope,kind,updated)')
                    yield connection
            except sqlite3.Error:
                raise BackendError('knowledge_unavailable', 'Local knowledge database is unavailable', 503) from None
            finally:
                if connection is not None:
                    connection.close()

    def save(self, workspace, value, source):
        allowed = {'kind', 'title', 'summary', 'content', 'id'}
        if not isinstance(value, dict) or set(value) - allowed:
            raise BackendError('invalid_knowledge', 'Invalid record fields')
        kind = value.get('kind')
        if kind not in ('memory', 'note'):
            raise BackendError('invalid_knowledge', 'Expected memory or note')
        title = _text(value.get('title'), 256, 'title')
        content = _text(value.get('content'), MAX_CONTENT, 'content')
        summary = _text(value.get('summary', ''), 1024, 'summary', allow_empty=kind == 'memory')
        identifier = value.get('id')
        scope = self.scope(workspace)
        now = utc_now()
        with self._database() as database:
            database.execute('BEGIN IMMEDIATE')
            if identifier is None:
                if database.execute('SELECT COUNT(*) FROM knowledge WHERE scope=?', (scope,)).fetchone()[0] >= MAX_RECORDS:
                    raise BackendError('knowledge_limit', 'Workspace knowledge library is full', 409)
                if database.execute('SELECT COUNT(*) FROM knowledge').fetchone()[0] >= MAX_TOTAL_RECORDS:
                    raise BackendError('knowledge_limit', 'Local knowledge library is full', 409)
                identifier = uuid.uuid4().hex
                database.execute('INSERT INTO knowledge VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                                 (identifier, scope, kind, title, summary, content, now, now, source))
            else:
                self._record(database, scope, identifier, kind)
                database.execute('UPDATE knowledge SET title=?, summary=?, content=?, updated=?, source=? WHERE id=? AND scope=?',
                                 (title, summary, content, now, source, identifier, scope))
            return self._record(database, scope, identifier)

    @staticmethod
    def _record(database, scope, identifier, kind=None):
        if not isinstance(identifier, str) or not re.fullmatch(r'[a-f0-9]{32}', identifier):
            raise BackendError('invalid_knowledge', 'Invalid record identifier')
        row = database.execute('SELECT * FROM knowledge WHERE scope=? AND id=?', (scope, identifier)).fetchone()
        if row is None or (kind is not None and row['kind'] != kind):
            raise BackendError('knowledge_not_found', 'Record does not exist in this workspace', 404)
        result = dict(row)
        result.pop('scope', None)
        return result

    def read(self, workspace, identifier, kind=None):
        with self._database() as database:
            return self._record(database, self.scope(workspace), identifier, kind)

    def delete(self, workspace, identifier, kind=None):
        scope = self.scope(workspace)
        with self._database() as database:
            database.execute('BEGIN IMMEDIATE')
            self._record(database, scope, identifier, kind)
            database.execute('DELETE FROM knowledge WHERE scope=? AND id=?', (scope, identifier))
        return {'deleted': identifier}

    def search(self, workspace, query='', kind=None, limit=20, offset=0, include_memory=False):
        query = _text(query, 512, 'query', allow_empty=True)
        if (kind not in (None, 'memory', 'note') or type(limit) is not int or not 1 <= limit <= 100
                or type(offset) is not int or not 0 <= offset <= MAX_RECORDS):
            raise BackendError('invalid_knowledge', 'Invalid search filters')
        with self._database() as database:
            rows = database.execute('SELECT * FROM knowledge WHERE scope=? ORDER BY updated DESC,id',
                                    (self.scope(workspace),)).fetchall()
        terms = query.casefold().split()
        matches = []
        for raw in rows:
            row = dict(raw)
            if kind is not None and row['kind'] != kind:
                continue
            text = ' '.join(row[key] for key in ('title', 'summary', 'content')).casefold()
            if not all(term in text for term in terms):
                continue
            row.pop('scope', None)
            if row['kind'] == 'note' or not include_memory:
                row.pop('content', None)
            matches.append(row)
        results = []
        remaining = MAX_RESULT_BYTES
        for row in matches[offset:offset+limit]:
            # Exact serialized result size includes escaped text.
            cost = len(json.dumps(row, ensure_ascii=False).encode('utf-8'))
            if cost > remaining:
                if not results:
                    raise BackendError('knowledge_result_limit', 'Use read_note or a narrower query')
                break
            results.append(row)
            remaining -= cost
        end = offset + len(results)
        return {'records': results, 'total': len(matches), 'nextOffset': end if end < len(matches) else None}
