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
