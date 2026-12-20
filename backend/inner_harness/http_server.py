"""Authenticated loopback-only HTTP boundary for the independent service."""

import hmac
import json
import mimetypes
import os
import re
import socket
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .errors import BackendError


MAX_BODY_BYTES = 1024 * 1024
MAX_ARTIFACT_BYTES = 16 * 1024 * 1024


class _Handler(BaseHTTPRequestHandler):
    server_version = 'InnerHarness/0.1'
    sys_version = ''
    protocol_version = 'HTTP/1.0'

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def log_message(self, *args):
        # Request paths and credentials do not enter default stderr logs.
        pass

    def do_GET(self):
        self._dispatch()

    def do_POST(self):
        self._dispatch()

    def do_HEAD(self):
        self._dispatch()

    do_PUT = do_HEAD
    do_DELETE = do_HEAD
    do_OPTIONS = do_HEAD
    do_PATCH = do_HEAD
    do_TRACE = do_HEAD
    do_CONNECT = do_HEAD

    def send_error(self, code, message=None, explain=None):
        # BaseHTTPRequestHandler parsing/unknown-method errors share JSON shape.
        self.close_connection = True
        if code == 501:
            try:
                self._authenticate()
            except BackendError as error:
                self._error(error)
                return
            code = 405
        self._error(BackendError('invalid_request', 'Invalid HTTP request', code))

    def _dispatch(self):
        self.close_connection = True
        try:
            self._authenticate()
            parsed = urlsplit(self.path)
            if parsed.scheme or parsed.netloc or parsed.fragment:
                raise BackendError('invalid_path', 'Invalid request path', 400)
            if re.search(r'%(?![0-9a-fA-F]{2})', parsed.path):
                raise BackendError('invalid_path', 'Invalid request path', 400)
            segments = parsed.path.split('/')
            if parsed.path == '/health':
                self._method('GET')
                self._json(200, {'status': 'ok'})
                return
            if parsed.path == '/v1/skills':
                if self.command == 'GET':
                    self._json(200, self.server.service.list_skills())
                else:
                    self._method('POST')
                    self._json(200, self.server.service.save_skill(self._body(reject_duplicates=True)))
                return
            if len(segments) == 4 and segments[:3] == ['', 'v1', 'skills']:
                name = unquote(segments[3], encoding='utf-8', errors='strict')
                if self.command == 'DELETE':
                    self._json(200, self.server.service.delete_skill(name))
                else:
                    self._method('GET')
                    self._json(200, self.server.service.read_skill(name))
                return
            if parsed.path == '/v1/sessions':
                if self.command == 'GET':
                    query = parse_qs(parsed.query, keep_blank_values=True, errors='strict')
                    if set(query) - {'view', 'q', 'offset', 'limit'} or any(len(values) != 1 for values in query.values()):
                        raise BackendError('invalid_query', 'Unknown or duplicate task query', 400)
                    options = {name: values[0] for name, values in query.items()}
                    for name in ('offset', 'limit'):
                        if name in options:
                            if not re.fullmatch(r'[0-9]{1,18}', options[name]):
                                raise BackendError('invalid_query', 'Pagination must be a nonnegative integer', 400)
                            options[name] = int(options[name])
                    self._json(200, self.server.service.list_sessions(**options))
                    return
                self._method('POST')
                payload = self._body() if self._length() else {}
                if not isinstance(payload, dict) or set(payload) - {'workspace', 'permission_mode'}:
                    raise BackendError('invalid_body', 'Expected a workspace path', 400)
                if payload.get('workspace') is None:
                    raise BackendError('workspace_required', 'Select and apply a working folder before starting a task', 409)
                self._json(201, self.server.service.create_session(**payload))
                return
            if len(segments) < 4 or segments[:3] != ['', 'v1', 'sessions']:
                raise BackendError('not_found', 'Route not found', 404)
            session_id = unquote(segments[3], encoding='utf-8', errors='strict')
            if not re.fullmatch(r'[A-Za-z0-9_-]+', session_id):
                raise BackendError('invalid_path', 'Invalid session identifier', 400)
            if len(segments) == 4:
                self._method('GET')
                self._json(200, self.server.service.status(session_id))
            elif len(segments) == 5 and segments[4] == 'permission':
                self._method('POST')
                payload = self._body(reject_duplicates=True)
                if not isinstance(payload, dict) or set(payload) != {'mode'}:
                    raise BackendError('invalid_body', 'Expected a task permission mode')
                self._json(200, self.server.service.set_permission_mode(session_id, payload['mode']))
            elif len(segments) == 5 and segments[4] == 'knowledge':
                if self.command == 'GET':
                    query = parse_qs(parsed.query, keep_blank_values=True, errors='strict')
                    if set(query) - {'query', 'kind', 'limit', 'offset'} or any(len(values) != 1 for values in query.values()):
                        raise BackendError('invalid_query', 'Invalid knowledge query')
                    options = {key: values[0] for key, values in query.items()}
                    for key in ('limit', 'offset'):
                        if key in options:
                            if not re.fullmatch(r'[0-9]{1,5}', options[key]):
                                raise BackendError('invalid_query', 'Invalid knowledge pagination')
                            options[key] = int(options[key])
                    self._json(200, self.server.service.list_knowledge(session_id, **options))
                else:
                    self._method('POST')
                    self._json(200, self.server.service.save_knowledge(session_id, self._body(reject_duplicates=True)))
            elif len(segments) == 6 and segments[4] == 'knowledge':
                identifier = segments[5]
                if self.command == 'DELETE':
                    self._json(200, self.server.service.delete_knowledge(session_id, identifier))
                else:
                    self._method('GET')
                    self._json(200, self.server.service.read_knowledge(session_id, identifier))
            elif len(segments) == 5 and segments[4] == 'metadata':
                self._method('POST')
                self._json(200, self.server.service.update_metadata(session_id, self._body(reject_duplicates=True)))
            elif len(segments) == 5 and segments[4] == 'workspace':
                self._method('POST')
                payload = self._body()
                if not isinstance(payload, dict) or set(payload) != {'workspace'}:
                    raise BackendError('invalid_body', 'Expected only a workspace path', 400)
                self._json(200, self.server.service.set_workspace(session_id, payload['workspace']))
            elif len(segments) == 5 and segments[4] == 'messages':
                self._method('POST')
                payload = self._body()
                if (not isinstance(payload, dict) or not isinstance(payload.get('text'), str)
                        or not payload['text'].strip()):
                    raise BackendError('invalid_body', 'A nonempty text string is required', 400)
                options = {'workspace': payload['workspace']} if 'workspace' in payload else {}
                self._json(202, self.server.service.submit(session_id, payload['text'], **options))
            elif len(segments) == 5 and segments[4] == 'cancel':
                self._method('POST')
                self._empty_or_json_body()
                self._json(200, self.server.service.cancel(session_id))
            elif len(segments) == 5 and segments[4] == 'events':
                self._method('GET')
                query = parse_qs(parsed.query, keep_blank_values=True)
                values = query.get('after', ['0'])
                if len(values) != 1 or not re.fullmatch(r'[0-9]+', values[0]) or len(values[0]) > 18:
                    raise BackendError('invalid_query', 'after must be a nonnegative integer', 400)
                self._json(200, {'events': self.server.service.events(session_id, int(values[0]))})
            elif len(segments) >= 6 and segments[4] == 'artifacts':
                self._method('GET')
                relative = unquote('/'.join(segments[5:]), encoding='utf-8', errors='strict')
                if (not relative or relative.startswith('/') or '\\' in relative or ':' in relative
                        or any(ord(char) < 32 for char in relative)
                        or any(part in ('', '.', '..') for part in relative.split('/'))):
                    raise BackendError('invalid_path', 'Invalid artifact path', 400)
                self._artifact(self.server.service.artifact_path(session_id, relative))
            else:
                raise BackendError('not_found', 'Route not found', 404)
        except BackendError as error:
            self._error(error)
        except (KeyError, FileNotFoundError, IsADirectoryError):
            self._error(BackendError('not_found', 'Resource not found', 404))
        except (UnicodeError, ValueError):
            self._error(BackendError('invalid_request', 'Invalid request', 400))
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            pass
        except Exception:
            self._error(BackendError('internal_error', 'Internal server error', 500))

    def _authenticate(self):
        authorization = self.headers.get_all('Authorization', [])
        if (len(authorization) != 1 or not hmac.compare_digest(
                authorization[0].encode('utf-8'), ('Bearer ' + self.server.token).encode('utf-8'))):
            raise BackendError('unauthorized', 'Authentication required', 401)
        hosts = self.headers.get_all('Host', [])
        allowed = ('127.0.0.1:%d' % self.server.server_port, 'localhost:%d' % self.server.server_port)
        if len(hosts) != 1 or hosts[0].lower() not in allowed:
            raise BackendError('invalid_host', 'Host is not allowed', 403)
        origins = self.headers.get_all('Origin', [])
        if origins and (len(origins) != 1 or origins[0].lower() != 'http://' + hosts[0].lower()):
            raise BackendError('invalid_origin', 'Origin is not allowed', 403)

    def _method(self, allowed):
        if self.command != allowed:
            raise BackendError('method_not_allowed', 'Method not allowed', 405)

    def _length(self):
        if self.headers.get_all('Transfer-Encoding', []):
            raise BackendError('invalid_body', 'Transfer encoding is not supported', 400)
        lengths = self.headers.get_all('Content-Length', [])
        if not lengths:
            return 0
        if len(lengths) != 1 or not re.fullmatch(r'[0-9]+', lengths[0]) or len(lengths[0]) > 20:
            raise BackendError('invalid_body', 'Invalid content length', 400)
        length = int(lengths[0])
        if length > MAX_BODY_BYTES:
            raise BackendError('body_limit', 'Request body exceeds byte limit', 413)
        return length

    def _empty_or_json_body(self):
        if self._length():
            self._body()

    def _body_bytes(self):
        length = self._length()
        self._body_read_started = True
        chunks = []
        remaining = length
        deadline = time.monotonic() + 5
        while remaining:
            timeout = deadline - time.monotonic()
            if timeout <= 0:
                raise BackendError('request_timeout', 'Request body timed out', 408)
            self.connection.settimeout(timeout)
            chunk = self.rfile.read1(min(65536, remaining))
            if not chunk:
                raise BackendError('invalid_body', 'Incomplete request body', 400)
            chunks.append(chunk)
            remaining -= len(chunk)
        return b''.join(chunks)

    def _body(self, reject_duplicates=False):
        raw = self._body_bytes()
        try:
            def object_pairs(items):
                result = {}
                for key, value in items:
                    if key in result:
                        raise ValueError('Duplicate field')
                    result[key] = value
                return result
            return json.loads(raw.decode('utf-8'),
                              object_pairs_hook=object_pairs if reject_duplicates else None,
                              parse_constant=lambda value: (_ for _ in ()).throw(ValueError()))
        except (ValueError, UnicodeError, RecursionError):
            raise BackendError('invalid_body', 'Invalid JSON body', 400) from None

    def _error(self, error):
        message = str(error.message).replace(self.server.token, '[redacted]')
        self._json(error.status, {'error': {'kind': error.kind, 'message': message}})
        self.wfile.flush()
        # Win7 may reset a socket if it is closed with unread request data.
        # For valid framing, discard only the declared bounded body.
        # For rejected framing, half-close the response first, then drain a
        # small bounded amount of opaque data. Never parse rejected requests.
        if (getattr(self, 'command', None) == 'POST' and getattr(self, 'headers', None) is not None
                and not getattr(self, '_body_read_started', False)):
            try:
                self._body_bytes()
            except BackendError:
                if not getattr(self, '_body_read_started', False):
                    try:
                        self.connection.shutdown(socket.SHUT_WR)
                        deadline = time.monotonic() + .25
                        remaining = 65536
                        while remaining:
                            timeout = deadline - time.monotonic()
                            if timeout <= 0:
                                break
                            self.connection.settimeout(timeout)
                            chunk = self.rfile.read1(min(remaining, 4096))
                            if not chunk:
                                break
                            remaining -= len(chunk)
                    except OSError:
                        pass
            except OSError:
                pass

    def _json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def _artifact(self, path):
        with path.open('rb') as handle:
            size = os.fstat(handle.fileno()).st_size
            if size > MAX_ARTIFACT_BYTES:
                raise BackendError('artifact_limit', 'Artifact exceeds byte limit', 413)
            content_type = mimetypes.guess_type(str(path))[0] or 'application/octet-stream'
            self.send_response(200)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(size))
            self.send_header('Content-Disposition', "attachment; filename*=UTF-8''" + quote(path.name, safe=''))
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            remaining = size
            deadline = time.monotonic() + 15
            while remaining:
                timeout = deadline - time.monotonic()
                if timeout <= 0:
                    break
                self.connection.settimeout(timeout)
                chunk = handle.read(min(65536, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)


def make_server(service, token, port=0):
    if not isinstance(token, str) or not token or '\r' in token or '\n' in token:
        raise ValueError('A nonempty token is required')
    server = ThreadingHTTPServer(('127.0.0.1', port), _Handler)
    server.daemon_threads = True
    server.service = service
    server.token = token
    return server
