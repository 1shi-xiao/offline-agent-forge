"""Independent JSON/SSE OpenAI-compatible stdlib transport.

The caller observes cancellation and a total deadline. Daemon transport workers
may outlive it while OS DNS resolution finishes; a shared adapter caps these at
two and exposes their count. Late responses are discarded by the caller.
"""

import http.client
import json
import math
import queue
import socket
import threading
import time
from urllib.parse import urlsplit

from .errors import ModelError
from .context import normalize_usage

MAX_SSE_EVENT_BYTES = 1048576
DEFAULT_MAX_STREAM_BYTES = 32 * 1024 * 1024


def _response_limit(scope, limit):
    return ModelError('model_response_limit',
                      'Model response exceeds byte limit (%s: %d bytes). '
                      '请减少单次输出或拆分任务；此限制与上下文窗口大小不同。' % (scope, limit), False)


class OpenAICompatibleModel:
    def __init__(self, base_url, model, api_key='', timeout=15,
                 max_response_bytes=1048576, max_output_tokens=None,
                 max_stream_bytes=DEFAULT_MAX_STREAM_BYTES):
        try:
            parsed = urlsplit(base_url)
            port = parsed.port
        except (TypeError, ValueError):
            raise ValueError('Invalid model base URL') from None
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment or '\\' in base_url
                or any(ord(char) < 33 for char in base_url)):
            raise ValueError('Invalid model base URL')
        if not isinstance(model, str) or not model:
            raise ValueError('Model name must be nonempty')
        if not isinstance(api_key, str) or '\r' in api_key or '\n' in api_key:
            raise ValueError('Invalid API key')
        if (not isinstance(timeout, (int, float)) or isinstance(timeout, bool)
                or not math.isfinite(timeout) or timeout <= 0):
            raise ValueError('Timeout must be positive and finite')
        if (not isinstance(max_response_bytes, int) or isinstance(max_response_bytes, bool)
                or max_response_bytes <= 0):
            raise ValueError('Response limit must be positive')
        if (not isinstance(max_stream_bytes, int) or isinstance(max_stream_bytes, bool)
                or max_stream_bytes <= 0):
            raise ValueError('Stream wire limit must be positive')
        self._scheme = parsed.scheme
        self._host = parsed.hostname
        self._port = port
        path = parsed.path.rstrip('/')
        self._path = path if path.endswith('/chat/completions') else path + '/chat/completions'
        self.model = model
        self._api_key = api_key
        self.timeout = timeout
        self.max_response_bytes = max_response_bytes
        self.max_stream_bytes = max_stream_bytes
        if (max_output_tokens is not None and
                (not isinstance(max_output_tokens, int) or isinstance(max_output_tokens, bool)
                 or not 1 <= max_output_tokens <= 65536)):
            raise ValueError('Invalid output token limit')
        self.max_output_tokens = max_output_tokens
        self._transport_slots = threading.BoundedSemaphore(2)
        self._transport_lock = threading.Lock()
        self._in_flight_requests = 0

    @property
    def in_flight_requests(self):
        """Active transport workers, including cancelled/timed-out OS calls."""
        with self._transport_lock:
            return self._in_flight_requests

    def complete(self, messages, tools, cancel):
        return self._run(messages, tools, cancel)

    def summarize(self, messages, cancel, max_output_tokens):
        """Use the same configured endpoint without tools or shared limit mutation."""
        return self._run(messages, [], cancel, output_limit=max_output_tokens)

    def complete_stream(self, messages, tools, cancel, on_delta):
        """Deliver deltas on the caller thread; only return a complete message."""
        return self._run(messages, tools, cancel, on_delta)

    def _run(self, messages, tools, cancel, on_delta=None, output_limit=None):
        self._check_cancel(cancel)
        deadline = time.monotonic() + self.timeout
        if not self._transport_slots.acquire(blocking=False):
            raise ModelError('model_busy', 'Model transport capacity is occupied', True)
        with self._transport_lock:
            self._in_flight_requests += 1
        results = queue.Queue()

        def transport():
            try:
                publish = (lambda delta: results.put(('delta', delta))) if on_delta else None
                result = self._complete(messages, tools, cancel, deadline, publish, output_limit)
                results.put((True, result))
            except ModelError as error:
                results.put((False, error))
            except Exception:
                results.put((False, ModelError('model_transport_error', 'Model transport failed', True)))
            finally:
                with self._transport_lock:
                    self._in_flight_requests -= 1
                self._transport_slots.release()

        worker = threading.Thread(target=transport, name='model-transport', daemon=True)
        try:
            worker.start()
        except Exception:
            with self._transport_lock:
                self._in_flight_requests -= 1
            self._transport_slots.release()
            raise ModelError('model_transport_error', 'Model transport could not start', True) from None
        while True:
            self._check_cancel(cancel)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ModelError('model_timeout', 'Model request timed out', True)
            try:
                successful, result = results.get(timeout=min(0.025, remaining))
            except queue.Empty:
                continue
            self._check_cancel(cancel)
            if time.monotonic() >= deadline:
                raise ModelError('model_timeout', 'Model request timed out', True)
            if successful == 'delta':
                on_delta(result)
                continue
            if successful:
                return result
            raise result

    def _complete(self, messages, tools, cancel, deadline, publish=None, output_limit=None):
        self._check_cancel(cancel)
        payload = {'model': self.model, 'messages': messages, 'stream': publish is not None}
        limit = self.max_output_tokens if output_limit is None else output_limit
        if limit is not None:
            payload['max_tokens'] = limit
        if publish is not None:
            payload['stream_options'] = {'include_usage': True}
        if tools:
            payload['tools'] = tools
        try:
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
        except (TypeError, ValueError, UnicodeError, RecursionError):
            raise ModelError('model_protocol_error', 'Invalid model request', False) from None
        headers = {'Content-Type': 'application/json; charset=utf-8',
                   'Accept': 'text/event-stream, application/json' if publish else 'application/json'}
        if self._api_key:
            headers['Authorization'] = 'Bearer ' + self._api_key
        connection_type = http.client.HTTPSConnection if self._scheme == 'https' else http.client.HTTPConnection
        connection = connection_type(self._host, self._port, timeout=self.timeout)
        response_holder = []

        def interrupt_socket():
            response = response_holder[0] if response_holder else None
            sock = self._socket(connection, response)
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        watchdog = threading.Timer(max(0, deadline - time.monotonic()), interrupt_socket)
        watchdog.daemon = True
        watchdog.start()
        try:
            self._set_timeout(connection, None, deadline)
            connection.connect()
            self._check_cancel(cancel)
            self._set_timeout(connection, None, deadline)
            connection.request('POST', self._path, body=body, headers=headers)
            self._set_timeout(connection, None, deadline)
            response = connection.getresponse()
            response_holder.append(response)
            self._check_cancel(cancel)
            if response.status != 200:
                if response.status in (400, 413, 422):
                    # Only a structured error code can trigger a smaller retry.
                    # Never retain or echo the service's error text.
                    limit = min(16384, self.max_response_bytes)
                    try:
                        self._set_timeout(connection, response, deadline)
                        raw = response.read(limit + 1)
                        data = json.loads(raw.decode('utf-8')) if len(raw) <= limit else None
                        error = data.get('error') if isinstance(data, dict) else None
                    except (ValueError, OSError, http.client.HTTPException, RecursionError):
                        error = None
                    self._check_cancel(cancel)
                    if isinstance(error, dict) and error.get('code') == 'context_length_exceeded':
                        raise ModelError('provider_context_limit', 'Model rejected the context length.')
                raise ModelError('model_http_error', 'Model HTTP status %d' % response.status,
                                 response.status == 429 or 500 <= response.status <= 599)
            streaming = publish is not None and response.getheader('Content-Type', '').split(';')[0].strip().lower() == 'text/event-stream'
            wire_limit = self.max_stream_bytes if streaming else self.max_response_bytes
            wire_scope = 'SSE wire data' if streaming else 'JSON response'
            declared_size = response.getheader('Content-Length')
            if declared_size is not None:
                try:
                    declared_size = int(declared_size)
                except ValueError:
                    raise ModelError('model_protocol_error', 'Invalid model response length', False) from None
                if declared_size < 0:
                    raise ModelError('model_protocol_error', 'Invalid model response length', False)
                if declared_size > wire_limit:
                    raise _response_limit(wire_scope, wire_limit)
            chunks = []
            count = 0
            assembler = StreamMessage(publish, self.max_response_bytes) if streaming else None
            while True:
                self._check_cancel(cancel)
                self._set_timeout(connection, response, deadline)
                chunk = response.read1(min(65536, wire_limit - count + 1))
                if not chunk:
                    break
                count += len(chunk)
                if count > wire_limit:
                    raise _response_limit(wire_scope, wire_limit)
                if assembler:
                    assembler.feed(chunk)
                else:
                    chunks.append(chunk)
            self._check_cancel(cancel)
            if declared_size is not None and count != declared_size:
                raise ModelError('model_protocol_error', 'Incomplete model response', False)
            return assembler.finish() if assembler else self._assistant(b''.join(chunks))
        except ModelError:
            raise
        except (socket.timeout, TimeoutError):
            self._check_cancel(cancel)
            raise ModelError('model_timeout', 'Model request timed out', True) from None
        except (OSError, http.client.HTTPException, ValueError, UnicodeError):
            self._check_cancel(cancel)
            if time.monotonic() >= deadline:
                raise ModelError('model_timeout', 'Model request timed out', True) from None
            raise ModelError('model_transport_error', 'Model transport failed', True) from None
        finally:
            watchdog.cancel()
            if response_holder:
                response_holder[0].close()
            connection.close()

    @staticmethod
    def _check_cancel(cancel):
        if cancel.is_set():
            raise ModelError('model_cancelled', 'Model request cancelled', False)

    @staticmethod
    def _set_timeout(connection, response, deadline):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ModelError('model_timeout', 'Model request timed out', True)
        sock = OpenAICompatibleModel._socket(connection, response)
        if sock is not None:
            sock.settimeout(remaining)

    @staticmethod
    def _socket(connection, response):
        sock = connection.sock
        if sock is None and response is not None and response.fp is not None:
            # HTTP/1.0 closes connection.sock after headers; the response owns it.
            sock = getattr(getattr(response.fp, 'raw', None), '_sock', None)
        return sock

    @staticmethod
    def _assistant(raw):
        try:
            data = json.loads(raw.decode('utf-8'), parse_constant=lambda value: (_ for _ in ()).throw(ValueError()))
            choices = data['choices']
            if not isinstance(choices, list) or not choices:
                raise ValueError()
            message = choices[0]['message']
            if not isinstance(message, dict) or message.get('role') != 'assistant':
                raise ValueError()
            content = message.get('content')
            if content is not None and not isinstance(content, str):
                raise ValueError()
            calls = message.get('tool_calls', [])
            if not isinstance(calls, list):
                raise ValueError()
            capped = choices[0].get('finish_reason') == 'length'
            normalized = []
            seen = set()
            for call in ([] if capped else calls):
                call_id = call['id']
                function = call['function']
                name = function['name']
                arguments = function['arguments']
                if (call.get('type') != 'function' or not isinstance(call_id, str) or not call_id
                        or call_id in seen or not isinstance(name, str) or not name):
                    raise ValueError()
                seen.add(call_id)
                if isinstance(arguments, dict):
                    arguments = json.dumps(arguments, ensure_ascii=False, allow_nan=False)
                if not isinstance(arguments, str):
                    raise ValueError()
                normalized.append({'id': call_id, 'type': 'function',
                                   'function': {'name': name, 'arguments': arguments}})
            result = {'role': 'assistant', 'content': content, 'tool_calls': normalized}
            if capped:
                result['_finish_reason'] = 'length'
            for field in ('reasoning', 'reasoning_content'):
                if isinstance(message.get(field), str):
                    result[field] = message[field]
            usage = normalize_usage(data.get('usage'), provider_fields=True)
            if usage is not None:
                result['_usage'] = usage
            return result
        except (ValueError, TypeError, KeyError, IndexError, UnicodeError, RecursionError):
            raise ModelError('model_protocol_error', 'Invalid model response', False) from None


class StreamMessage:
    """Separate event/assembled bounds from repeated SSE transport metadata."""
    def __init__(self, publish, max_message_bytes=1048576):
        self.publish = publish
        self.buffer = b''
        self.lines = []
        self.event_bytes = 0
        self.message_bytes = 0
        self.max_message_bytes = max_message_bytes
        self.message = {'role': 'assistant', 'content': None, 'tool_calls': []}
        self.calls = {}
        self.terminal = False
        self.done = False
        self.usage = None
        self.finish_reason = None

    def feed(self, chunk):
        self.buffer += chunk
        while b'\n' in self.buffer:
            line, self.buffer = self.buffer.split(b'\n', 1)
            if line:
                self.event_bytes += len(line) + 1
                if self.event_bytes > MAX_SSE_EVENT_BYTES:
                    raise _response_limit('SSE event', MAX_SSE_EVENT_BYTES)
            line = line.rstrip(b'\r')
            if not line:
                if self.lines:
                    self._event(b'\n'.join(self.lines))
                    self.lines = []
                self.event_bytes = 0
            elif line.startswith(b'data:'):
                self.lines.append(line[5:].lstrip(b' '))
        if self.event_bytes + len(self.buffer) > MAX_SSE_EVENT_BYTES:
            raise _response_limit('SSE event', MAX_SSE_EVENT_BYTES)

    def _account(self, value):
        self.message_bytes += len(value.encode('utf-8'))
        if self.message_bytes > self.max_message_bytes:
            raise _response_limit('assembled response', self.max_message_bytes)

    def _event(self, raw):
        try:
            if raw == b'[DONE]':
                self.done = True
                return
            if self.done:
                raise ValueError()
            data = json.loads(raw.decode('utf-8'))
            if not isinstance(data, dict):
                raise ValueError()
            if 'error' in data:
                # An HTTP-200 stream can carry a server-side failure (for
                # example vLLM reasoning/tool parser initialization). This is
                # not malformed SSE. Never persist its arbitrary body/traceback.
                raise ModelError('model_stream_error',
                                 'Model server returned a streaming error; check server logs and reasoning/tool parser configuration',
                                 False)
            usage = normalize_usage(data.get('usage'), provider_fields=True)
            if usage is not None:
                self.usage = usage
            choices = data.get('choices')
            if choices == []:  # optional usage frame
                return
            choice = choices[0]
            if choice.get('index', 0) != 0:
                return
            if self.terminal:
                # Only usage-only events and DONE may follow a terminal
                # choice. In particular, a later stop/tool_calls must never
                # clear a length cap and authorize its discarded tool calls.
                raise ValueError()
            delta = choice.get('delta', {})
            if not isinstance(delta, dict) or delta.get('role') not in (None, 'assistant'):
                raise ValueError()
            display = {}
            for field in ('content', 'reasoning', 'reasoning_content'):
                value = delta.get(field)
                if value is not None:
                    if not isinstance(value, str):
                        raise ValueError()
                    self._account(value)
                    self.message[field] = (self.message.get(field) or '') + value
                    if value:
                        display[field] = value
            for call in delta.get('tool_calls') or []:
                index = call['index']
                if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < 100:
                    raise ValueError()
                target = self.calls.setdefault(index, {'id': '', 'type': 'function',
                                                       'function': {'name': '', 'arguments': ''}})
                if call.get('type') not in (None, 'function'):
                    raise ValueError()
                for field in ('id',):
                    if call.get(field) is not None:
                        if not isinstance(call[field], str):
                            raise ValueError()
                        self._account(call[field])
                        target[field] += call[field]
                function = call.get('function', {})
                # vLLM declares partial tool metadata as nullable. A null is
                # an absent increment, not a replacement for an earlier value.
                if function is None:
                    function = {}
                if not isinstance(function, dict):
                    raise ValueError()
                for field in ('name', 'arguments'):
                    if function.get(field) is not None:
                        if not isinstance(function[field], str):
                            raise ValueError()
                        self._account(function[field])
                        target['function'][field] += function[field]
            finish = choice.get('finish_reason')
            if finish is not None:
                if finish not in ('stop', 'tool_calls', 'length'):
                    raise ValueError()
                self.terminal = True
                self.finish_reason = finish
            if display:
                self.publish(display)
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, UnicodeError, RecursionError):
            raise ModelError('model_protocol_error', 'Invalid model stream', False) from None

    def finish(self):
        if self.buffer.strip() or self.lines or not (self.done or self.terminal):
            raise ModelError('model_protocol_error', 'Incomplete model stream', False)
        self.message['tool_calls'] = [self.calls[index] for index in sorted(self.calls)]
        raw = json.dumps({'choices': [{'message': self.message, 'finish_reason': self.finish_reason}]},
                         ensure_ascii=False).encode('utf-8')
        if len(raw) > self.max_message_bytes:
            raise _response_limit('assembled response', self.max_message_bytes)
        result = OpenAICompatibleModel._assistant(raw)
        if self.usage is not None:
            result['_usage'] = self.usage
        return result
