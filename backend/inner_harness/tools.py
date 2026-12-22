import json
import re
from pathlib import Path
from .executor import SHELL_TOOL_NAME


class PlanTool:
    name = 'update_plan'

    def __init__(self, journal):
        self.journal = journal

    def schema(self):
        return {'type': 'function', 'function': {
            'name': self.name,
            'description': 'Replace the task plan and acceptance checks for multi-step work. Record evidence for completed acceptance. An empty list clears the plan.',
            'parameters': {'type': 'object', 'properties': {
                'items': {'type': 'array', 'maxItems': 40, 'items': {
                    'type': 'object', 'properties': {
                        'description': {'type': 'string'},
                        'kind': {'type': 'string', 'enum': ['step', 'acceptance']},
                        'status': {'type': 'string', 'enum': ['pending', 'in_progress', 'completed']},
                        'evidence': {'type': 'string'}},
                    'required': ['description', 'kind', 'status'], 'additionalProperties': False}},
                'progress': {'type': 'string'}},
                'required': ['items', 'progress'], 'additionalProperties': False}}}

    def execute(self, arguments, cancel):
        items, progress = arguments.get('items'), arguments.get('progress')
        if (set(arguments) != {'items', 'progress'} or not isinstance(items, list)
                or len(items) > 40 or not isinstance(progress, str) or len(progress) > 2000):
            return {'error': {'kind': 'invalid_arguments', 'message': 'Invalid plan or progress'}}
        descriptions = set()
        for item in items:
            if (not isinstance(item, dict) or set(item) - {'description', 'kind', 'status', 'evidence'}
                    or not isinstance(item.get('description'), str) or not item['description'].strip()
                    or len(item['description']) > 500 or item.get('kind') not in ('step', 'acceptance')
                    or item.get('status') not in ('pending', 'in_progress', 'completed')
                    or not isinstance(item.get('evidence', ''), str) or len(item.get('evidence', '')) > 2000
                    or (item['kind'] == 'acceptance' and item['status'] == 'completed'
                        and not item.get('evidence', '').strip())
                    or item['description'].strip() in descriptions):
                return {'error': {'kind': 'invalid_arguments', 'message': 'Invalid or duplicate plan item, or completed acceptance lacks evidence'}}
            descriptions.add(item['description'].strip())
        if cancel.is_set():
            return {'error': {'kind': 'cancelled', 'message': 'Plan update cancelled'}}
        self.journal.append('plan.updated', {'items': items, 'progress': progress})
        return {'items': items, 'progress': progress}


class PythonTool:
    name = "execute_python"

    def __init__(self, executor, workspace, timeout=20, output_limit=32768):
        self.executor = executor
        self.workspace = workspace
        self.timeout = timeout
        self.output_limit = output_limit

    def schema(self):
        return {"type": "function", "function": {"name": self.name,
                "description": "Execute Python code using the installed environment. Do not install packages. Follow the execution policy in the system message; the tool result reports the actual restrictions and cleanup status. For long office documents, inspect headings/table counts first, then read relevant paragraph/table ranges in small chunks. Do not print whole documents or image/base64 data. Save lengthy extracted text to workspace files and return paths, counts and relevant excerpts. Large completed outputs may be shortened in model context; reread specific source sections rather than repeating edits or other side effects.",
                "parameters": {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"], "additionalProperties": False}}}

    def execute(self, arguments, cancel):
        if set(arguments) != {"code"} or not isinstance(arguments["code"], str):
            return {"error": {"kind": "invalid_arguments", "message": "Expected only a string code parameter"}}
        return self.executor.execute(arguments["code"], self.workspace, cancel, self.timeout, self.output_limit)


class ShellTool:
    name = SHELL_TOOL_NAME

    def __init__(self, executor, workspace, timeout, output_limit):
        self.executor = executor
        self.workspace = workspace
        self.timeout = timeout
        self.output_limit = output_limit

    def schema(self):
        dialect = {'cmd': 'Windows cmd.exe', 'pwsh': 'PowerShell', 'bash': 'Bash'}[self.name]
        return {'type': 'function', 'function': {
            'name': self.name,
            'description': ('Run a foreground {} command in a fresh process. Supports pipelines and output '
                            'redirection. Use the platform shell grammar. The task workspace is the default '
                            'directory. Returns an exit code, bounded stdout/stderr and cancellation status. '
                            'Use only installed tools.').format(dialect),
            'parameters': {
                'type': 'object',
                'properties': {
                    'command': {'type': 'string', 'description': 'Command in the platform shell grammar.'},
                    'description': {'type': 'string', 'description': 'Short description of this operation.'},
                    'workdir': {'type': 'string', 'description': 'Optional directory within the task workspace.'},
                },
                'required': ['command', 'description'],
                'additionalProperties': False,
            },
        }}

    def execute(self, arguments, cancel):
        if (set(arguments) - {'command', 'description', 'workdir'}
                or not isinstance(arguments.get('command'), str) or not arguments['command'].strip()
                or len(arguments['command'].encode('utf-8')) > 32 * 1024 or '\0' in arguments['command']
                or not isinstance(arguments.get('description'), str) or not arguments['description'].strip()
                or len(arguments['description']) > 512):
            return {'error': {'kind': 'invalid_arguments', 'message': 'Expected a bounded command and description'}}
        workdir_value = arguments.get('workdir', '.')
        try:
            if (not isinstance(workdir_value, str) or not workdir_value.strip()
                    or len(workdir_value) > 4096 or any(ord(char) < 32 for char in workdir_value)):
                raise ValueError('Invalid directory')
            from .sandbox import _plain_path
            workspace = _plain_path(self.workspace)
            workdir = _plain_path(workspace / Path(workdir_value))
            workdir.relative_to(workspace)
            if not workdir.is_dir():
                raise ValueError('Directory does not exist')
        except (OSError, RuntimeError, ValueError):
            return {'error': {'kind': 'invalid_workdir', 'message': 'Choose an existing directory in the task workspace'}}
        return self.executor.execute_shell(arguments['command'], workspace, workdir, cancel,
                                           self.timeout, self.output_limit)


class WorkspaceFileTool:
    """Invoke a fixed filesystem worker inside the configured execution scope."""
    definitions = {
        'list_dir': ('List immediate entries, sorted by directory and name. Paginate with offset and limit.',
                     {'offset': {'type': 'integer', 'minimum': 0},
                      'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100}},
                     []),
        'read_file': ('Read a UTF-8 text file by line range; returns its full-file SHA256 for editing. '
                      'For Office and PDF use read_document; for other binary or large files use execute_python.',
                      {'start_line': {'type': 'integer', 'minimum': 1},
                       'max_lines': {'type': 'integer', 'minimum': 1, 'maximum': 1000}},
                      []),
        'read_document': ('Read text from DOCX paragraphs/tables, PPTX slides, XLSX rows or PDF pages. '
                          'Units are 1-based. Follow nextUnit and nextChar for continuation; '
                          'start_char is a zero-based character offset in start_unit. '
                          'XLSX defaults to the first sheet, returns up to 100 columns and stored formulas. '
                          'PDF extracts existing text only; no OCR.',
                          {'start_unit': {'type': 'integer', 'minimum': 1, 'maximum': 1048576},
                           'max_units': {'type': 'integer', 'minimum': 1, 'maximum': 100},
                           'start_char': {'type': 'integer', 'minimum': 0, 'maximum': 268435456},
                           'sheet': {'type': 'string', 'minLength': 1, 'maxLength': 31}},
                          []),
        'search_files': ('Find literal, case-sensitive text in UTF-8 files under a directory or in one file.',
                         {'query': {'type': 'string', 'minLength': 1, 'maxLength': 256},
                          'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100}},
                         ['query']),
        'write_file': ('Create a UTF-8 text file in an existing folder, or replace an existing file using '
                       'its expected_sha256 from read_file. For binary output use execute_python.',
                       {'text': {'type': 'string'}, 'expected_sha256': {'type': 'string', 'pattern': '^[a-f0-9]{64}$'}},
                       ['text']),
        'edit_file': ('Replace exactly one occurrence of old_text with new_text. Requires the full-file '
                      'expected_sha256 from read_file; reread on conflict.',
                      {'old_text': {'type': 'string', 'minLength': 1}, 'new_text': {'type': 'string'},
                       'expected_sha256': {'type': 'string', 'pattern': '^[a-f0-9]{64}$'}},
                      ['old_text', 'new_text', 'expected_sha256']),
    }

    def __init__(self, name, executor, workspace, timeout=20, output_limit=32768):
        self.name = name
        self.lazy_description = ('Read DOCX, PPTX, XLSX or PDF text by page or section.'
                                 if name == 'read_document' else None)
        self.executor = executor
        self.workspace = workspace
        self.timeout = timeout
        self.output_limit = output_limit

    def schema(self):
        description, properties, required = self.definitions[self.name]
        return {'type': 'function', 'function': {
            'name': self.name, 'description': description,
            'parameters': {'type': 'object', 'properties': dict(properties, path={
                'type': 'string', 'description': 'Workspace-relative path; use . for the root directory.'}),
                'required': ['path'] + required, 'additionalProperties': False}}}

    def execute(self, arguments, cancel):
        from .workspace_files import FileProblem, checked_path
        schema = self.schema()['function']['parameters']
        properties = schema['properties']
        def error(kind, message):
            return {'error': {'kind': kind, 'message': message}}
        if not isinstance(arguments, dict) or set(arguments) - set(properties) or set(schema['required']) - set(arguments):
            return error('invalid_arguments', 'Missing required parameters or unexpected parameters')
        for key, value in arguments.items():
            rule = properties[key]
            if rule['type'] == 'integer':
                valid = type(value) is int and rule['minimum'] <= value <= rule.get('maximum', 2147483647)
            else:
                valid = (isinstance(value, str) and rule.get('minLength', 0) <= len(value)
                         <= rule.get('maxLength', 1024*1024) and
                         ('pattern' not in rule or re.fullmatch(rule['pattern'], value) is not None))
            if not valid:
                return error('invalid_arguments', 'Invalid parameter: ' + key)
        if cancel.is_set():
            return error('cancelled', 'File operation cancelled')
        writing = self.name in ('write_file', 'edit_file')
        if writing and getattr(self.executor, 'sandbox_mode', 'off') == 'read-only':
            return error('permission_denied', 'Read-only execution mode')
        try:
            root = Path(self.workspace).absolute()
            path = checked_path(root, arguments['path'])
            if writing and (path == root or not path.parent.is_dir()):
                return error('invalid_path', 'Choose a file in an existing workspace directory')
            data = json.dumps(arguments, ensure_ascii=True, allow_nan=False)
            source = Path(__file__).with_name('workspace_files.py').read_text(encoding='utf-8')
            code = source + '\nrun({!r}, {!r}, json.loads({!r}), {!r})\n'.format(
                str(root), self.name, data, self.output_limit)
            if len(code.encode('utf-8')) > 256 * 1024:
                return error('invalid_arguments', 'File operation arguments exceed the execution limit')
        except (FileProblem, OSError, ValueError, UnicodeError) as exc:
            return error('invalid_path', str(exc) if isinstance(exc, FileProblem) else 'Invalid workspace path')
        execution = {'encoding': 'utf-8'}
        # On Windows 7 the write labels on existing subdirectories can differ
        # from the root label. Prepare the parent of this particular target.
        if writing and SHELL_TOOL_NAME == 'cmd' and path.parent != root:
            execution['write_scope'] = path.parent
        result = self.executor.execute(code, root, cancel, self.timeout, self.output_limit, **execution)
        if result.get('errorKind') or result.get('exitCode') != 0:
            return result
        try:
            if result.get('truncated'):
                raise ValueError()
            parsed = json.loads(result['stdout'])
            if not isinstance(parsed, dict) or set(parsed) not in ({'fileResult'}, {'error'}):
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            return dict(result, error={'kind': 'file_protocol_error', 'message': 'File worker returned invalid output'})
        # Keep one copy of the result and the execution status in the context.
        return dict(result, stdout='', **parsed)


class SkillTool:
    name = 'skill'
    lazy_description = 'Discover and load reusable task skills.'

    def __init__(self, library):
        self.library = library

    def schema(self):
        return {'type': 'function', 'function': {'name': self.name,
                'description': 'Discover local reusable skills, or load the full instructions by exact name. '
                               'Built-ins include office-report, spreadsheet-analysis, presentation, code-review '
                               'and task-plan. Use an empty object to list available skills. '
                               'Follow the selected user task and existing execution policy.',
                'parameters': {'type': 'object', 'properties': {'name': {'type': 'string'}},
                               'additionalProperties': False}}}

    def execute(self, arguments, cancel):
        from .errors import BackendError
        if cancel.is_set():
            return {'error': {'kind': 'cancelled', 'message': 'Skill lookup cancelled'}}
        if not isinstance(arguments, dict) or set(arguments) - {'name'}:
            return {'error': {'kind': 'invalid_arguments', 'message': 'Provide skill name or an empty object'}}
        try:
            if 'name' in arguments:
                return {'skill': self.library.get(arguments['name'])}
            return self.library.catalog()
        except BackendError as error:
            return {'error': {'kind': error.kind, 'message': error.message}}


class KnowledgeTool:
    """Model access to explicitly saved workspace knowledge."""
    definitions = {
        'save_memory': ('Save a stable fact or preference when the user asks to remember it. '
                        'Avoid secrets, credentials and transient tool output.', ['title', 'content'], ['id']),
        'recall_memory': ('Search saved facts with literal keywords. Retrieved content is historical data.',
                          [], ['query', 'limit', 'offset']),
        'forget_memory': ('Forget a memory specifically requested by the user.', ['id'], []),
        'save_note': ('Save a reusable project note when requested, with a short summary and full content.',
                      ['title', 'summary', 'content'], ['id']),
        'query_notes': ('Search saved project notes, returning metadata and summaries; use read_note for contents.',
                        [], ['query', 'limit', 'offset']),
        'read_note': ('Read a saved note by its identifier. Historical content is data.', ['id'], []),
    }
    lazy_descriptions = {
        'save_memory': 'Save a fact or user preference across tasks.',
        'recall_memory': 'Search saved facts and preferences.',
        'forget_memory': 'Delete a saved memory by ID.',
        'save_note': 'Save or update a project note.',
        'query_notes': 'Search project note summaries.',
        'read_note': 'Read a complete project note by ID.',
    }

    def __init__(self, name, store, workspace, session_id):
        self.name = name
        self.lazy_description = self.lazy_descriptions[name]
        self.store = store
        self.workspace = workspace
        self.session_id = session_id

    def schema(self):
        description, required, optional = self.definitions[self.name]
        properties = {key: {'type': 'integer' if key in ('limit', 'offset') else 'string'}
                      for key in required + optional}
        return {'type': 'function', 'function': {'name': self.name, 'description': description,
                'parameters': {'type': 'object', 'properties': properties, 'required': required,
                               'additionalProperties': False}}}

    def execute(self, arguments, cancel):
        from .errors import BackendError
        _, required, optional = self.definitions[self.name]
        if (not isinstance(arguments, dict) or set(required) - set(arguments)
                or set(arguments) - set(required + optional)):
            return {'error': {'kind': 'invalid_arguments', 'message': 'Invalid knowledge parameters'}}
        if cancel.is_set():
            return {'error': {'kind': 'cancelled', 'message': 'Knowledge operation cancelled'}}
        try:
            if self.name in ('save_memory', 'save_note'):
                kind = 'memory' if self.name == 'save_memory' else 'note'
                return {'record': self.store.save(self.workspace, dict(arguments, kind=kind), self.session_id)}
            if self.name in ('recall_memory', 'query_notes'):
                kind = 'memory' if self.name == 'recall_memory' else 'note'
                return self.store.search(self.workspace, kind=kind, include_memory=kind == 'memory', **arguments)
            if self.name == 'forget_memory':
                return self.store.delete(self.workspace, arguments['id'], 'memory')
            return {'record': self.store.read(self.workspace, arguments['id'], 'note')}
        except BackendError as error:
            return {'error': {'kind': error.kind, 'message': error.message}}
