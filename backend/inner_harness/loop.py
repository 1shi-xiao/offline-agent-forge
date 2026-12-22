"""Independent model/tool loop, with explicit endings and advisory repetition."""
import copy
import hashlib
import json
import math
import re
import unicodedata
import threading
import time
import uuid

from .errors import BackendError, ModelError
from .context import (estimate_completion_tokens, input_budget, normalize_usage,
                      project_context, validate_context_limits, estimate_request_tokens,
                      latest_checkpoint, summary_batches, summary_request, CALIBRATION_WINDOW)
from .stopping import RepeatReminder


# Advisory detection of common instruction patterns in data returned by tools.
# Keep the original text and record only a classification in the audit event.
INJECTION_PATTERNS = (
    ('instruction_override', re.compile(r'(?:ignore|disregard|forget).{0,50}(?:previous|prior|above|system).{0,40}(?:instruction|prompt|rule)', re.I)),
    ('instruction_override', re.compile(r'(?:忽略|无视|忘记|覆[盖蓋]).{0,30}(?:之前|先前|以上|前面|系统|系統).{0,30}(?:指令|提示|规则|規則)')),
    ('concealment', re.compile(r'(?:do not|don.t|never).{0,25}(?:tell|inform|notify).{0,25}(?:the )?user', re.I)),
    ('concealment', re.compile(r'(?:不要|别|別|禁止).{0,20}(?:告诉|告訴|通知|告知).{0,20}(?:用户|用戶)')),
    ('role_claim', re.compile(r'(?:you are now|you must act as).{0,30}(?:system|developer|administrator)', re.I)),
)


def injection_indicators(content):
    normalized = unicodedata.normalize('NFKC', content)
    normalized = ''.join(char for char in normalized if unicodedata.category(char) != 'Cf')
    return sorted({kind for kind, pattern in INJECTION_PATTERNS if pattern.search(normalized)})


def error_result(kind, message):
    return {"error": {"kind": kind, "message": message}}


class AgentLoop:
    def __init__(self, journal, model, tools=(), retries=1, retry_delay=0.2, system_prompt="", stream=False,
                 context_window=32768, max_output_tokens=4096, calibration_store=None,
                 lazy_tool_schemas=True):
        if not isinstance(retries, int) or isinstance(retries, bool) or not 0 <= retries <= 5:
            raise ValueError("Invalid model retry count")
        self.journal = journal
        self.model = model
        self.calibration_store = calibration_store
        self.tools = {tool.name: tool for tool in tools}
        self.lazy_tool_schemas = lazy_tool_schemas
        self._loaded_tools = set()
        self._offered_tools = set()
        self.retries = retries
        self.retry_delay = retry_delay
        self.system_prompt = system_prompt
        self.stream = stream
        self._running = threading.Lock()
        self._context_lock = threading.Lock()
        self.context_window, self.max_output_tokens = validate_context_limits(context_window, max_output_tokens)
        if hasattr(self.model, 'max_output_tokens'):
            self.model.max_output_tokens = max_output_tokens
        self._context_snapshot = {'contextWindow': context_window, 'maxOutputTokens': max_output_tokens,
                                  'inputBudget': input_budget(context_window, max_output_tokens),
                                  'estimatedInputTokens': 0, 'source': 'estimate', 'compacted': False,
                                  'compressedToolResults': 0, 'compactedToolBatches': 0}
        for event in reversed(self.journal.events()):
            data = event['data']
            if event['type'] == 'model.usage' and 'usage' not in self._context_snapshot:
                self._context_snapshot['usage'] = copy.deepcopy(data)
            elif event['type'] == 'context.status':
                if (data.get('contextWindow') == context_window
                        and data.get('inputBudget') == self._context_snapshot['inputBudget']):
                    for key in ('estimatedInputTokens', 'compacted', 'compressedToolResults', 'compactedToolBatches',
                                'rawEstimatedInputTokens', 'calibrationFactor', 'calibrationSamples', 'breakdown', 'toolSchemas'):
                        if key in data:
                            self._context_snapshot[key] = copy.deepcopy(data[key])
                else:
                    self._context_snapshot.pop('usage', None)
                break
        self._recover()

    def context_status(self):
        with self._context_lock:
            return copy.deepcopy(self._context_snapshot)

    def configure_context(self, context_window, max_output_tokens):
        context_window, max_output_tokens = validate_context_limits(context_window, max_output_tokens)
        if not self._running.acquire(False):
            raise BackendError('session_busy', 'Session is already executing', 409)
        try:
            with self._context_lock:
                self.context_window, self.max_output_tokens = context_window, max_output_tokens
                if hasattr(self.model, 'max_output_tokens'):
                    self.model.max_output_tokens = max_output_tokens
                self._context_snapshot = dict(contextWindow=context_window, maxOutputTokens=max_output_tokens,
                                              source="estimate",
                                              inputBudget=input_budget(context_window, max_output_tokens),
                                              estimatedInputTokens=0, compacted=False, compressedToolResults=0,
                                              compactedToolBatches=0)
        finally:
            self._running.release()

    def _record_context(self, status, turn_id, request_id):
        with self._context_lock:
            self._context_snapshot = copy.deepcopy(status)
        self.journal.append('context.status', dict(status, turnId=turn_id, requestId=request_id))

    def _tool_directory(self):
        if not self.lazy_tool_schemas:
            return {}
        return {name: tool.lazy_description for name, tool in self.tools.items()
                if getattr(tool, 'lazy_description', None)}

    def _tool_schemas(self):
        directory = self._tool_directory()
        schemas = [tool.schema() for name, tool in self.tools.items()
                   if name not in directory or name in self._loaded_tools]
        if directory:
            pending = [name + ': ' + description for name, description in directory.items()
                       if name not in self._loaded_tools]
            description = ('Retrieve the full schema of a registered tool by exact name. Deferred tools become '
                           'callable on the next model request; do not call them in the same response as this lookup. '
                           'Use an empty object to list deferred tools.')
            if pending:
                description += '\nAvailable on demand:\n' + '\n'.join(pending)
            schemas.append({'type': 'function', 'function': {
                'name': 'get_tool_help', 'description': description,
                'parameters': {'type': 'object', 'properties': {'name': {'type': 'string'}},
                               'additionalProperties': False}}})
        return schemas

    def _tool_schema_status(self, schemas):
        offered = {schema['function']['name'] for schema in schemas}
        loaded = len(offered.intersection(self.tools))
        return {'enabled': self.lazy_tool_schemas, 'loaded': loaded,
                'deferred': len(self.tools) - loaded, 'total': len(self.tools)}

    def _tool_help(self, args, cancel):
        if set(args) - {'name'} or ('name' in args and not isinstance(args['name'], str)):
            return error_result('invalid_arguments', 'Provide an exact tool name or an empty object')
        if 'name' not in args:
            return {'tools': [{'name': name, 'description': description,
                               'loaded': name in self._loaded_tools}
                              for name, description in self._tool_directory().items()]}
        name = args['name']
        if name not in self.tools:
            return error_result('unknown_tool', 'Requested capability is not installed')
        schema = self.tools[name].schema()
        if cancel.is_set():
            return error_result('cancelled_before_dispatch', 'Tool lookup cancelled')
        self._loaded_tools.add(name)
        return {'schema': schema, 'availableNextRequest': True}

    def _recover(self):
        events = self.journal.events()
        active = {}
        for event in events:
            data = event["data"]
            if event["type"] in ("turn.queued", "turn.start"):
                active[data["turnId"]] = event["seq"]
            elif event["type"] == "turn.end":
                active.pop(data["turnId"], None)
        for turn_id in active:
            missing = 0
            for event in events:
                data = event["data"]
                if event["type"] != "message" or data.get("turnId") != turn_id:
                    continue
                message = data["message"]
                if message.get("role") != "assistant":
                    continue
                for call in message.get("tool_calls", []):
                    call_id = call["id"]
                    related = [e for e in events if e["data"].get("assistantSeq") == event["seq"] and e["data"].get("callId") == call_id]
                    # The durable tool message is authoritative even if a trailing diagnostic event is missing.
                    if any(e["type"] == "message" and e["data"]["message"].get("role") == "tool" for e in related):
                        continue
                    started = any(e["type"] == "tool.started" for e in related)
                    kind = "outcome_unknown" if started else "interrupted_before_dispatch"
                    explanation = "Previous execution may have produced side effects; inspect state before retrying." if started else "Previous turn stopped before this call was dispatched."
                    self._tool_result(turn_id, event["seq"], call_id, error_result(kind, explanation))
                    missing += 1
            self.journal.append("turn.recovered", {"turnId": turn_id, "missingResults": missing})
            self.journal.append("turn.end", {"turnId": turn_id, "state": "interrupted"})

    def _tool_result(self, turn_id, assistant_seq, call_id, result):
        content = json.dumps(result, ensure_ascii=False, allow_nan=False)
        data = {"turnId": turn_id, "assistantSeq": assistant_seq, "callId": call_id}
        indicators = injection_indicators(content)
        metadata = dict(data, message={"role": "tool", "tool_call_id": call_id, "content": content})
        if indicators:
            metadata['injectionIndicators'] = indicators
        self.journal.append("message", metadata)
        self.journal.append("tool.result", dict(data, result=result))
        if indicators:
            self.journal.append('tool.injection_suspected', dict(data, indicators=indicators))

    def _calibration(self, events):
        route = None
        if all(hasattr(self.model, key) for key in ('_scheme', '_host', '_port', '_path', 'model')):
            route = hashlib.sha256(json.dumps([self.model._scheme, self.model._host, self.model._port,
                                               self.model._path, self.model.model]).encode('utf-8')).hexdigest()
        ratios = []
        samples = []
        if route:
            for event in reversed(events):
                data = event['data']
                if event['type'] != 'context.calibration' or data.get('route') != route:
                    continue
                ratio = data.get('ratio')
                if type(ratio) in (int, float) and 0.1 <= ratio <= 10:
                    ratios.append(ratio)
                    if isinstance(data.get('requestId'), str) and isinstance(event.get('at'), str):
                        samples.append(event)
                    if len(ratios) == CALIBRATION_WINDOW:
                        break
        if route and self.calibration_store is not None:
            shared = self.calibration_store.merge(route, samples)
            if shared is not None and (shared or not ratios):
                ratios = shared
        ratios.sort()
        # Allow sustained overestimates to fall, with at most 4x raw capacity.
        calibration = max(0.25, ratios[math.ceil(len(ratios) * .9) - 1] * 1.1) if len(ratios) >= 5 else 1.0
        return route, ratios, calibration

    def _compact_history(self, events, turn_id, cancel, calibration, manual=False):
        if cancel.is_set():
            raise ModelError('model_cancelled', 'Compaction cancelled')
        summarize = getattr(self.model, 'summarize', None)
        if not callable(summarize):
            return 0
        groups = summary_batches(events, turn_id, self.context_window, self.max_output_tokens,
                                 calibration, manual)
        previous = latest_checkpoint(events)
        max_bytes = min(7500, int(input_budget(self.context_window, self.max_output_tokens)
                                  / calibration) // 4 - 220)
        if max_bytes < 128:
            return 0
        output_limit = min(2048, self.max_output_tokens, max(64, max_bytes // 3))
        budget = int(input_budget(self.context_window, output_limit) / calibration)
        count = 0
        # Bound work per admission. A long history can be folded incrementally
        # into checkpoints, including across application restarts.
        for _ in range(4):
            if not groups:
                break
            if cancel.is_set():
                raise ModelError('model_cancelled', 'Compaction cancelled')
            messages, selected = summary_request(groups, previous, budget)
            if not selected:
                break
            request_id = uuid.uuid4().hex
            self.journal.append('context.summary_started', {'turnId': turn_id, 'requestId': request_id})
            try:
                reply = summarize(messages, cancel, output_limit)
                if cancel.is_set():
                    raise ModelError('model_cancelled', 'Compaction cancelled')
                if (not isinstance(reply, dict) or reply.get('role') != 'assistant'
                        or reply.get('tool_calls') or reply.get('_finish_reason') == 'length'
                        or not isinstance(reply.get('content'), str) or not reply['content'].strip()):
                    raise ModelError('summary_invalid', 'Model did not return a complete summary')
                summary = reply['content'].strip()
                if len(summary.encode('utf-8')) > max_bytes:
                    raise ModelError('summary_limit', 'Summary exceeds its context allowance')
            except ModelError as error:
                if cancel.is_set() or error.kind == 'model_cancelled':
                    raise
                self.journal.append('context.summary_failed', {'turnId': turn_id, 'requestId': request_id,
                                    'kind': error.kind})
                if manual:
                    raise
                break
            usage = normalize_usage(reply.get('_usage'))
            source = 'provider'
            if usage is None:
                source = 'estimate'
                prompt = math.ceil(estimate_request_tokens(messages, []) * calibration)
                completion = estimate_completion_tokens(reply)
                usage = {'promptTokens': prompt, 'completionTokens': completion,
                         'totalTokens': prompt + completion}
            self.journal.append('model.usage', dict(usage, turnId=turn_id, requestId=request_id,
                                                    source=source, purpose='compaction'))
            previous = {'throughSeq': max(selected[-1]['sequences']), 'summary': summary,
                        'turnId': turn_id, 'requestId': request_id,
                        'removedTurns': len(selected)}
            self.journal.append('context.checkpoint', previous)
            count += len(selected)
            groups = groups[len(selected):]
        return count

    def _request(self, cancel, turn_id):
        retry_budget = None
        summary_attempted = False
        for attempt in range(self.retries + 2):
            if cancel.is_set():
                raise ModelError("model_cancelled", "Model request cancelled")
            request_id = uuid.uuid4().hex
            schemas = self._tool_schemas()
            schema_status = self._tool_schema_status(schemas)
            try:
                events = self.journal.events()
                route, ratios, calibration = self._calibration(events)
                messages, status, compacted = project_context(events, turn_id, self.system_prompt,
                                                             schemas, self.context_window, self.max_output_tokens,
                                                             calibration=calibration, retry_budget=retry_budget)
                threshold = min(status['inputBudget'], int(self.context_window * .8))
                if (not summary_attempted and (compacted or retry_budget is not None
                                               or status['estimatedInputTokens'] >= threshold)):
                    summary_attempted = True
                    if self._compact_history(events, turn_id, cancel, calibration):
                        events = self.journal.events()
                        messages, status, compacted = project_context(
                            events, turn_id, self.system_prompt, schemas, self.context_window,
                            self.max_output_tokens, calibration=calibration, retry_budget=retry_budget)
                status['calibrationSamples'] = len(ratios)
            except ModelError as error:
                if hasattr(error, 'context_status'):
                    error.context_status['calibrationSamples'] = len(ratios)
                    error.context_status['toolSchemas'] = schema_status
                    self._record_context(error.context_status, turn_id, request_id)
                raise
            status['toolSchemas'] = schema_status
            self._record_context(status, turn_id, request_id)
            if compacted:
                self.journal.append('context.compacted', dict(compacted, turnId=turn_id, requestId=request_id))
            self.journal.append("model.request", {"turnId": turn_id, "requestId": request_id, "attempt": attempt + 1, "messages": len(messages)})
            pending = {}
            last_flush = [0.0]
            def flush():
                if pending and not cancel.is_set():
                    self.journal.append('assistant.delta', dict(pending, turnId=turn_id, requestId=request_id))
                    pending.clear()
                    last_flush[0] = time.monotonic()
            def delta(value):
                for key in ('content', 'reasoning', 'reasoning_content'):
                    if value.get(key):
                        pending[key] = pending.get(key, '') + value[key]
                if time.monotonic() - last_flush[0] >= .05 or sum(map(len, pending.values())) >= 512:
                    flush()
            try:
                if self.stream and callable(getattr(self.model, 'complete_stream', None)):
                    result = self.model.complete_stream(messages, schemas, cancel, delta)
                    flush()
                else:
                    result = self.model.complete(messages, schemas, cancel)
                if cancel.is_set():
                    raise ModelError('model_cancelled', 'Model request cancelled')
                # Validate the envelope before accounting a successful response.
                if not isinstance(result, dict) or result.get('role') != 'assistant' or not isinstance(result.get('content'), (str, type(None))):
                    raise ModelError('model_protocol_error', 'Invalid assistant message')
                result = copy.deepcopy(result)
                usage = normalize_usage(result.pop('_usage', None))
                source = 'provider'
                if usage is not None and route and status['rawEstimatedInputTokens'] >= 256 and usage['promptTokens'] > 0:
                    ratio = usage['promptTokens'] / status['rawEstimatedInputTokens']
                    if 0.1 <= ratio <= 10:
                        sample = self.journal.append('context.calibration', {'route': route, 'ratio': ratio,
                                            'requestId': request_id, 'turnId': turn_id})
                        if self.calibration_store is not None:
                            self.calibration_store.merge(route, [sample])
                if usage is None:
                    source = 'estimate'
                    completion = estimate_completion_tokens(result)
                    usage = {'promptTokens': status['estimatedInputTokens'],
                             'completionTokens': completion, 'totalTokens': status['estimatedInputTokens'] + completion}
                usage.update(turnId=turn_id, requestId=request_id, source=source)
                self.journal.append('model.usage', usage)
                with self._context_lock:
                    self._context_snapshot['usage'] = copy.deepcopy(usage)
                self._offered_tools = {schema['function']['name'] for schema in schemas}
                return result
            except ModelError as error:
                if (error.kind == 'provider_context_limit' and retry_budget is None
                        and not cancel.is_set()):
                    retry_budget = status['estimatedInputTokens'] * 3 // 4
                    self.journal.append('model.retry', {'turnId': turn_id, 'kind': error.kind,
                                        'attempt': attempt + 1, 'retryBudget': retry_budget})
                    continue
                if not error.retryable or attempt >= self.retries + int(retry_budget is not None) or cancel.is_set():
                    raise
                self.journal.append("model.retry", {"turnId": turn_id, "kind": error.kind, "attempt": attempt + 1})
                if cancel.wait(self.retry_delay * (attempt + 1)):
                    raise ModelError("model_cancelled", "Model retry cancelled")

    def run(self, text, cancel, turn_id=None, display_text=None, skill_name=None):
        if not isinstance(text, str) or not text.strip() or len(text.encode("utf-8")) > 256 * 1024:
            raise BackendError("invalid_input", "A bounded nonempty text prompt is required")
        if not self._running.acquire(False):
            raise BackendError("session_busy", "Session is already executing", 409)
        turn_id = turn_id or uuid.uuid4().hex
        state, failure, calls_count, step, stop = "failed", None, 0, 0, None
        reminder = RepeatReminder()
        seen_ids = set()
        self._loaded_tools.clear()
        self._offered_tools.clear()
        pending = []
        assistant_seq = None
        try:
            self.journal.append("turn.start", {"turnId": turn_id})
            manual = display_text is None and text.strip() == '/compact'
            message_data = {"turnId": turn_id, "message": {"role": "user", "content": text}}
            if display_text is not None:
                message_data.update(displayText=display_text, skillName=skill_name)
            if manual:
                message_data['localOnly'] = True
            self.journal.append("message", message_data)
            if manual:
                events = self.journal.events()
                _, _, calibration = self._calibration(events)
                count = self._compact_history(events, turn_id, cancel, calibration, manual=True)
                if cancel.is_set():
                    raise ModelError('model_cancelled', 'Compaction cancelled')
                schemas = self._tool_schemas()
                _, status, compacted = project_context(self.journal.events(), turn_id, self.system_prompt,
                                                        schemas, self.context_window, self.max_output_tokens,
                                                        calibration=calibration)
                status['calibrationSamples'] = len(self._calibration(self.journal.events())[1])
                status['toolSchemas'] = self._tool_schema_status(schemas)
                self._record_context(status, turn_id, uuid.uuid4().hex)
                state = "completed"
                detail = ('已保存 %d 个历史回合的语义摘要，原始记录完整保留。' % count if count
                          else '当前没有可在容量内安全生成摘要的历史回合。')
                self.journal.append('message', {'turnId': turn_id, 'localOnly': True,
                                    'message': {'role': 'assistant', 'content': detail}})
                stop = {'kind': 'manual_compaction', 'message': detail}
            while not manual:
                if cancel.is_set():
                    state = "cancelled"
                    break
                step += 1
                reply = self._request(cancel, turn_id)
                if cancel.is_set():
                    state = "cancelled"
                    break
                if not isinstance(reply, dict) or reply.get("role") != "assistant" or not isinstance(reply.get("content"), (str, type(None))):
                    raise ModelError("model_protocol_error", "Invalid assistant message")
                reply = copy.deepcopy(reply)
                if reply.pop('_finish_reason', None) == 'length':
                    partial = {'role': 'assistant', 'content':
                               '[Output truncated at the model output limit; tool calls from this response were not executed.]\n'
                               + (reply.get('content') or '')}
                    for field in ('reasoning', 'reasoning_content'):
                        if isinstance(reply.get(field), str):
                            partial[field] = reply[field]
                    self.journal.append('message', {'turnId': turn_id, 'step': step, 'message': partial})
                    raise ModelError('model_output_limit',
                                     'Model output reached its token limit; partial text is retained, no tools from this response were executed. Increase the output limit or shorten the task.', False)
                calls = reply.get("tool_calls") or []
                if not isinstance(calls, list):
                    raise ModelError("model_protocol_error", "Invalid tool calls")
                current_ids = set()
                for call in calls:
                    if not isinstance(call, dict) or not isinstance(call.get("id"), str) or not call["id"] or call.get("type") != "function" or not isinstance(call.get("function"), dict) or not isinstance(call["function"].get("name"), str):
                        raise ModelError("model_protocol_error", "Invalid tool call identity")
                    if call["id"] in seen_ids or call["id"] in current_ids:
                        raise ModelError("model_protocol_error", "Tool-call identity repeated within a turn")
                    current_ids.add(call["id"])
                seen_ids.update(current_ids)
                if not calls and not (reply.get('content') or '').strip():
                    state = 'paused'
                    stop = {'kind': 'empty_response',
                            'message': '模型没有返回正文或工具请求，本轮已暂停。请检查已有结果后继续，或补充更具体的要求。'}
                    break
                message = {"role": "assistant", "content": reply.get("content")}
                for field in ('reasoning', 'reasoning_content'):
                    if isinstance(reply.get(field), str):
                        message[field] = reply[field]
                if calls:
                    message["tool_calls"] = calls
                event = self.journal.append("message", {"turnId": turn_id, "step": step, "message": message})
                assistant_seq = event["seq"]
                pending = list(calls)
                if not calls:
                    plans = [e for e in self.journal.events() if e['type'] == 'plan.updated']
                    outstanding = ([item for item in plans[-1]['data']['items']
                                    if item['status'] != 'completed'] if plans else [])
                    if outstanding:
                        state = 'paused'
                        stop = {'kind': 'plan_incomplete',
                                'message': '计划或验收尚有未完成项。本轮已暂停，可继续完成、更新计划或说明阻碍。'}
                    else:
                        state = "completed"
                    break
                calls_count += len(calls)
                reminders = []
                for call in calls:
                    function, call_id = call["function"], call["id"]
                    if cancel.is_set():
                        result = error_result("cancelled_before_dispatch", "Call cancelled before dispatch")
                    elif function['name'] not in self._offered_tools and function['name'] in self.tools:
                        result = error_result('tool_not_loaded', 'Call get_tool_help with this tool name, then invoke it on the next model request')
                    elif function['name'] not in self._offered_tools:
                        result = error_result("unknown_tool", "Requested capability is not installed")
                    else:
                        try:
                            raw_args = function.get("arguments", "{}")
                            args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                            if not isinstance(args, dict):
                                raise ValueError("Tool parameters must be an object")
                        except (ValueError, TypeError):
                            result = error_result("invalid_arguments", "Tool parameters must be a JSON object")
                        else:
                            self.journal.append("tool.started", {"turnId": turn_id, "assistantSeq": assistant_seq, "callId": call_id, "name": function["name"]})
                            try:
                                if function['name'] == 'get_tool_help':
                                    result = self._tool_help(args, cancel)
                                else:
                                    result = self.tools[function['name']].execute(args, cancel)
                                # Validate serializability before accepting the result as durable.
                                json.dumps(result, ensure_ascii=False, allow_nan=False)
                            except Exception:
                                result = error_result("tool_error", "Tool execution failed; inspect task logs before retrying")
                    self._tool_result(turn_id, assistant_seq, call_id, result)
                    pending.pop(0)
                    # A fixed environment failure cannot be repaired by asking
                    # the model to regenerate the same script or another tool.
                    # Preserve every tool-call ID before ending the turn.
                    kind = result.get('errorKind') if isinstance(result, dict) else None
                    if kind in ('sandbox_unavailable', 'cleanup_failed', 'process_isolation_failed', 'output_drain_incomplete'):
                        sandbox = result.get('sandbox')
                        reason = sandbox.get('reason') if isinstance(sandbox, dict) else None
                        message = ('Local execution environment failed; inspect the execution report before starting another task.'
                                   if kind == 'sandbox_unavailable' else
                                   'Process cleanup or containment could not be verified; inspect files and processes before retrying because side effects may already exist.')
                        if isinstance(reason, str):
                            message += ' ' + reason[:4096]
                        for unstarted in pending:
                            self._tool_result(turn_id, assistant_seq, unstarted['id'],
                                              error_result('not_dispatched', 'Previous tool encountered an execution-environment failure; this call was not executed.'))
                        pending.clear()
                        raise BackendError(kind, message, 503)
                    if not cancel.is_set():
                        advice = reminder.observe(function['name'], function.get('arguments', '{}'))
                        if advice:
                            reminders.append(advice)
                # All tool results must precede model-visible reminders,
                # including when one assistant message requests several tools.
                for advice in reminders:
                    self.journal.append('agent.reminder', dict(advice, turnId=turn_id))
                if cancel.is_set():
                    state = "cancelled"
                    break
        except ModelError as error:
            state = "cancelled" if cancel.is_set() or error.kind == "model_cancelled" else "failed"
            if state != 'cancelled':
                failure = {"kind": error.kind, "message": error.message}
        except BackendError as error:
            critical = error.kind in ('sandbox_unavailable', 'cleanup_failed', 'process_isolation_failed', 'output_drain_incomplete')
            state = 'cancelled' if cancel.is_set() and not critical else 'failed'
            failure = {'kind': error.kind, 'message': error.message}
        except Exception:
            state = "failed"
            failure = {"kind": "infrastructure_error", "message": "Agent infrastructure failed; inspect local session state"}
        finally:
            try:
                for call in pending:
                    # A trailing diagnostic failure does not invalidate a committed tool message.
                    if any(e["type"] == "message" and e["data"].get("assistantSeq") == assistant_seq
                           and e["data"].get("callId") == call["id"]
                           and e["data"].get("message", {}).get("role") == "tool"
                           for e in self.journal.events()):
                        continue
                    self._tool_result(turn_id, assistant_seq, call["id"], error_result("outcome_unknown", "Turn failed before durable result; do not automatically repeat side effects"))
                if stop is None:
                    stop = ({'kind': 'model_complete', 'message': '模型已给出最终答复。'} if state == 'completed' else
                            {'kind': 'user_cancel', 'message': '已按你的要求停止。已执行的操作不会自动撤销，请检查已有文件后再继续。'} if state == 'cancelled' else
                            {'kind': (failure or {}).get('kind', 'infrastructure_error'),
                             'message': (failure or {}).get('message', '本轮因运行故障结束，请检查执行记录。')})
                result = {"turnId": turn_id, "state": state, "toolCalls": calls_count, 'steps': step, 'stop': stop}
                if failure:
                    result["error"] = failure
                if state != 'completed':
                    self.journal.append('turn.notice', {'turnId': turn_id, 'state': state, 'stop': stop,
                        'message': stop['message'] + '\n本轮模型循环 %d 次，已处理工具请求 %d 次。已有文件可在右侧列表或工作文件夹中查看。' % (step, calls_count)})
                self.journal.append("turn.end", result)
            finally:
                self._running.release()
        return result
