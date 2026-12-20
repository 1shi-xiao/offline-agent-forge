"""Read-only journal summaries and atomic, independent task display metadata.

Browsing never constructs a Journal: its constructor owns recovery and a writer
lock. Only explicit task activation is allowed to perform that recovery.
"""
import datetime
import json
import os
import re
import stat
import unicodedata
import uuid
from pathlib import Path

from .errors import BackendError


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _timestamp(value):
    if not isinstance(value, str):
        raise ValueError('Invalid timestamp')
    for pattern in ('%Y-%m-%dT%H:%M:%S.%fZ', '%Y-%m-%dT%H:%M:%SZ'):
        try:
            return datetime.datetime.strptime(value, pattern).replace(tzinfo=datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        except ValueError:
            pass
    raise ValueError('Invalid timestamp')


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError('Duplicate field')
        result[key] = value
    return result


def is_link(path):
    """CPython 3.7 is_symlink alone misses Windows directory junctions."""
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


def check_storage_path(path):
    """Reject traversal through an existing linked ancestor, including junctions."""
    for candidate in (path,) + tuple(path.parents):
        try:
            if is_link(candidate):
                raise BackendError('invalid_storage', 'Session storage cannot traverse a link', 400)
        except FileNotFoundError:
            continue
        except OSError:
            raise BackendError('invalid_storage', 'Session storage is unavailable', 400) from None


def _clean_text(value, limit):
    return ' '.join(''.join(c if unicodedata.category(c) not in ('Cc', 'Cs') else ' ' for c in value).split())[:limit]


def validate_metadata(changes):
    if not isinstance(changes, dict) or not changes or set(changes) - {'title', 'pinned', 'archived'}:
        raise BackendError('invalid_metadata', 'Expected title, pinned or archived fields', 400)
    result = dict(changes)
    if 'title' in result:
        title = result['title']
        if (not isinstance(title, str) or not 1 <= len(title.strip()) <= 80
                or any(unicodedata.category(c) in ('Cc', 'Cs') for c in title)):
            raise BackendError('invalid_metadata', 'Title must contain 1 to 80 characters without controls', 400)
        result['title'] = title.strip()
    for name in ('pinned', 'archived'):
        if name in result and type(result[name]) is not bool:
            raise BackendError('invalid_metadata', name + ' must be a boolean', 400)
    return result


def validate_query(view='active', q='', offset=0, limit=50):
    if (view not in ('active', 'archived', 'all') or not isinstance(q, str) or len(q) > 200
            or type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100):
        raise BackendError('invalid_query', 'Invalid task view, search or pagination', 400)


class TaskCatalog:
    def __init__(self, root):
        self.root = Path(root)
        self._cache = {}

    def directory(self, session_id):
        if not isinstance(session_id, str) or not re.fullmatch(r'[a-f0-9]{32}', session_id):
            raise BackendError('session_not_found', 'Session does not exist', 404)
        directory = self.root / session_id
        try:
            check_storage_path(self.root)
            if is_link(directory) or not directory.is_dir():
                raise ValueError()
        except (OSError, ValueError):
            raise BackendError('session_not_found', 'Session directory is missing or unsafe', 404) from None
        return directory

    def _file(self, directory, name, required=False):
        # Check the parent again immediately before every file operation.
        self.directory(directory.name)
        path = directory / name
        try:
            info = path.lstat()
        except FileNotFoundError:
            if required:
                raise BackendError('session_corrupt', 'Session metadata is missing', 409) from None
            return None
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400 or not stat.S_ISREG(info.st_mode):
            raise BackendError('session_corrupt', 'Session contains an unsafe file', 409)
        return path

    def _json(self, path):
        if path.stat().st_size > 1024 * 1024:
            raise ValueError('Metadata too large')
        with path.open('r', encoding='utf-8') as source:
            value = json.load(source, object_pairs_hook=_pairs)
        if not isinstance(value, dict):
            raise ValueError('Metadata must be an object')
        return value

    def session_metadata(self, session_id):
        directory = self.directory(session_id)
        try:
            metadata = self._json(self._file(directory, 'session.json', True))
            if metadata.get('sessionId') != session_id:
                raise ValueError('Session identity mismatch')
            if 'workspace' in metadata and (not isinstance(metadata['workspace'], str) or not Path(metadata['workspace']).is_absolute()):
                raise ValueError('Invalid workspace')
            if 'workspace' in metadata:
                metadata['workspace'].encode('utf-8')
            if metadata.get('permissionMode', 'auto') not in ('auto', 'readonly'):
                raise ValueError('Invalid permission mode')
            # Activation must not follow a planted events file or writer lock.
            for name in ('events.jsonl', '.writer.lock', 'task.json'):
                self._file(directory, name)
            return metadata
        except (OSError, ValueError, TypeError, UnicodeError, RecursionError):
            raise BackendError('session_corrupt', 'Session metadata is invalid', 409) from None

    def _task(self, directory):
        path = self._file(directory, 'task.json')
        if path is None:
            return {}
        value = self._json(path)
        changes = {name: value[name] for name in ('title', 'pinned', 'archived') if name in value}
        if changes:
            validate_metadata(changes)
        for name in ('createdAt', 'updatedAt'):
            if name in value:
                value[name] = _timestamp(value[name])
        return value

    def _signature(self, directory):
        result = []
        for name in ('session.json', 'task.json', 'events.jsonl', '.writer.lock'):
            path = self._file(directory, name, name == 'session.json')
            info = path.stat() if path else None
            result.append((name, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino) if info else (name, None))
        return tuple(result)

    def _events(self, directory):
        path = self._file(directory, 'events.jsonl')
        if path:
            if path.stat().st_size > 64 * 1024 * 1024:
                raise ValueError('Journal too large')
            with path.open('rb') as source:
                consumed = 0
                while True:
                    line = source.readline(4 * 1024 * 1024 + 1)
                    if not line:
                        break
                    consumed += len(line)
                    if consumed > 64 * 1024 * 1024:
                        raise ValueError('Journal too large')
                    if len(line) > 4 * 1024 * 1024 or not line.endswith(b'\n'):
                        raise ValueError('Incomplete or oversized journal record')
                    yield json.loads(line.decode('utf-8'))

    def summary(self, session_id, events=None):
        directory = self.directory(session_id)
        try:
            signature = (self._signature(directory), len(events) if events is not None else None)
            cached = self._cache.get(session_id)
            if cached and cached[0] == signature:
                return dict(cached[1])
            metadata = self.session_metadata(session_id)
            task = self._task(directory)
            fallback = datetime.datetime.fromtimestamp((directory / 'session.json').stat().st_mtime,
                                                       datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
            first_at, latest_at, prompt, state, pending = None, None, '', 'idle', set()
            records = events if events is not None else self._events(directory)
            for sequence, event in enumerate(records, 1):
                if (not isinstance(event, dict) or type(event.get('seq')) is not int or event['seq'] != sequence
                        or event.get('sessionId') != session_id or not isinstance(event.get('type'), str)
                        or not isinstance(event.get('data'), dict)):
                    raise ValueError('Invalid journal record')
                at = _timestamp(event['at']) if 'at' in event else fallback
                first_at = first_at or at
                latest_at = max(latest_at or at, at)
                data, kind = event['data'], event['type']
                if not prompt:
                    text = data.get('text') if kind == 'turn.queued' else None
                    message = data.get('message') if kind == 'message' else None
                    if isinstance(message, dict) and message.get('role') == 'user':
                        text = data.get('displayText', message.get('content'))
                    if isinstance(text, str) and text.strip():
                        prompt = _clean_text(text, 160)
                if kind in ('turn.queued', 'turn.start'):
                    if not isinstance(data.get('turnId'), str):
                        raise ValueError('Invalid turn identity')
                    pending.add(data['turnId'])
                elif kind == 'turn.end':
                    if not isinstance(data.get('turnId'), str) or not isinstance(data.get('state'), str):
                        raise ValueError('Invalid turn ending')
                    pending.discard(data['turnId'])
                    state = data['state']
                    state.encode('utf-8')
            if pending:
                state = 'interrupted'
            created = task.get('createdAt', first_at or fallback)
            updated = max(task.get('updatedAt', created), latest_at or created)
            summary = {'sessionId': session_id, 'title': task.get('title', prompt[:48] or '新任务'),
                       'pinned': task.get('pinned', False), 'archived': task.get('archived', False),
                       'createdAt': created, 'updatedAt': updated, 'preview': prompt,
                       'workspace': metadata.get('workspace', str(directory / 'workspace')),
                       'state': state, 'busy': False}
            # A concurrently growing log is never cached under its old stat key.
            if self._signature(directory) == signature[0]:
                self._cache[session_id] = (signature, dict(summary))
            return summary
        except BackendError:
            raise
        except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
            raise BackendError('session_corrupt', 'Task summary could not be read safely', 409) from None

    def write(self, session_id, changes, initialize=False):
        directory = self.directory(session_id)
        summary = self.summary(session_id)
        try:
            metadata = self._task(directory)
            metadata.setdefault('createdAt', summary['createdAt'])
            metadata.update(changes)
            metadata['updatedAt'] = metadata['createdAt'] if initialize else utc_now()
            temporary = directory / ('task.' + uuid.uuid4().hex + '.tmp')
            try:
                self.directory(session_id)
                with temporary.open('x', encoding='utf-8') as output:
                    json.dump(metadata, output, ensure_ascii=False, allow_nan=False)
                    output.flush()
                    os.fsync(output.fileno())
                self._file(directory, 'task.json')
                os.replace(str(temporary), str(directory / 'task.json'))
            finally:
                # Refuse to traverse a parent that changed while publishing.
                self.directory(session_id)
                if temporary.exists() and not is_link(temporary):
                    temporary.unlink()
        except OSError:
            raise BackendError('metadata_io_failed', 'Task metadata could not be saved', 500) from None
        self._cache.pop(session_id, None)
        return self.summary(session_id)

    def list(self, view='active', q='', offset=0, limit=50, live=None):
        validate_query(view, q, offset, limit)
        check_storage_path(self.root)
        rows, warnings = [], []
        for directory in self.root.iterdir():
            sid = directory.name
            if not re.fullmatch(r'[a-f0-9]{32}', sid):
                continue
            try:
                # Existing writers expose only completed append snapshots. This
                # cannot activate a task or repair its on-disk journal.
                events = live[sid]['journal'].events() if live and sid in live else None
                row = self.summary(sid, events)
            except BackendError as error:
                row = {'sessionId': sid, 'title': '无法读取的任务', 'pinned': False, 'archived': False,
                       'createdAt': '', 'updatedAt': '', 'preview': '', 'workspace': '',
                       'state': 'unavailable', 'busy': False, 'readOnly': True}
                warnings.append({'sessionId': sid, 'kind': error.kind, 'message': 'Task could not be read safely'})
            if live and sid in live:
                row.update(state=live[sid]['state'], busy=live[sid]['busy'])
            if view != 'all' and row['archived'] != (view == 'archived'):
                continue
            if q.casefold() not in '\n'.join(row[key] for key in ('title', 'preview', 'workspace')).casefold():
                continue
            rows.append(row)
        # Stable sorting makes the final ascending identity a deterministic tie breaker.
        rows.sort(key=lambda row: row['sessionId'])
        rows.sort(key=lambda row: row['updatedAt'], reverse=True)
        rows.sort(key=lambda row: row['pinned'], reverse=True)
        count = len(rows)
        return {'sessions': rows[offset:offset + limit], 'total': count,
                'nextOffset': offset + limit if offset + limit < count else None, 'warnings': warnings}
