"""User-managed reusable instructions, with explicit invocation and lazy loading."""
import json
import os
import re
import threading
import uuid
from pathlib import Path

from .errors import BackendError
from .task_catalog import check_storage_path


BUILTINS = {
    'office-report': {
        'title': '办公报告', 'description': '从工作材料生成结构清晰、证据可追溯的报告。',
        'prompt': '先梳理材料和报告受众，提取关键事实及数据，列出结构并形成报告。'
                  '区分事实、分析与建议，核对数字、引用和交付文件。任务：{input}',
    },
    'spreadsheet-analysis': {
        'title': '表格分析', 'description': '核查数据、计算指标并输出表格和分析。',
        'prompt': '识别工作簿、表头、字段和数据范围；检查缺失值、重复和数据类型。'
                  '保留源文件，生成分析结果并核对计算及行数。任务：{input}',
    },
    'presentation': {
        'title': '演示文稿', 'description': '根据材料和受众制作有逻辑的演示文稿。',
        'prompt': '明确受众、场景和核心信息，设计逐页结构，使用已安装的文稿库生成文件。'
                  '核对每页标题、内容、图表来源及输出路径。任务：{input}',
    },
    'code-review': {
        'title': '代码审查', 'description': '审查源文件、发现问题并给出可验证建议。',
        'prompt': '阅读相关源码和测试，按严重程度报告可复现的问题、文件位置、影响及修复建议。'
                  '核对已有实现，避免无依据的结论。任务：{input}',
    },
    'task-plan': {
        'title': '任务计划', 'description': '把复杂任务拆成步骤和可检查的验收项。',
        'prompt': '确认目标、约束和交付物，按依赖拆分步骤；用 update_plan 维护步骤和验收项。'
                  '根据实际结果记录证据、风险及剩余工作。任务：{input}',
    },
}
NAME = re.compile(r'[a-z][a-z0-9-]{0,47}')
RESERVED = {'compact', 'new', 'exit', 'skills'}
MAX_USER_SKILLS = 100
MAX_PROMPT_BYTES = 16384


def _invalid(message):
    return BackendError('invalid_skill', message, 400)


def validate_name(name):
    if not isinstance(name, str) or not NAME.fullmatch(name) or name in RESERVED:
        raise _invalid('Skill name must use lowercase letters, digits and hyphens')
    return name


def validate_skill(value):
    if not isinstance(value, dict) or set(value) != {'name', 'title', 'description', 'prompt'}:
        raise _invalid('Expected name, title, description and prompt')
    name = validate_name(value['name'])
    for key, limit in (('title', 100), ('description', 500), ('prompt', MAX_PROMPT_BYTES)):
        text = value[key]
        if (not isinstance(text, str) or not text.strip() or '\x00' in text
                or len(text.encode('utf-8')) > limit):
            raise _invalid('Invalid skill ' + key)
    if '{input}' not in value['prompt']:
        raise _invalid('Skill prompt must contain {input}')
    if name in BUILTINS:
        raise _invalid('Choose a different name for a custom skill')
    return dict(value)


class SkillLibrary:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.lock = threading.RLock()

    def _path(self, name):
        path = self.directory / (validate_name(name) + '.json')
        check_storage_path(path)
        return path

    def _read(self, name):
        path = self._path(name)
        if not path.is_file():
            raise BackendError('skill_not_found', 'Skill does not exist', 404)
        try:
            with path.open('rb') as source:
                raw = source.read(65537)
            if len(raw) > 65536:
                raise ValueError()
            value = validate_skill(json.loads(raw.decode('utf-8')))
            if value['name'] != name:
                raise ValueError()
        except (OSError, ValueError, UnicodeError, BackendError):
            raise BackendError('skill_invalid_file', 'Skill file is invalid', 400) from None
        return dict(value, source='user')

    def get(self, name):
        validate_name(name)
        with self.lock:
            if name in BUILTINS:
                return dict(BUILTINS[name], name=name, source='builtin')
            return self._read(name)

    def catalog(self):
        with self.lock:
            rows = [self.get(name) for name in BUILTINS]
            warnings = []
            check_storage_path(self.directory)
            if self.directory.is_dir():
                names = sorted(self.directory.glob('*.json'))
                for path in names[:MAX_USER_SKILLS]:
                    try:
                        rows.append(self._read(path.stem))
                    except BackendError:
                        warnings.append(path.name)
                if len(names) > MAX_USER_SKILLS:
                    warnings.append('skill_limit')
            return {'skills': [{key: row[key] for key in ('name', 'title', 'description', 'source')}
                               for row in rows], 'warnings': warnings}

    def save(self, value):
        value = validate_skill(value)
        name = value['name']
        with self.lock:
            path = self._path(name)
            self.directory.mkdir(parents=True, exist_ok=True)
            if not path.exists() and sum(1 for _ in self.directory.glob('*.json')) >= MAX_USER_SKILLS:
                raise BackendError('skill_limit', 'Custom skill library is full', 409)
            temporary = self.directory / (uuid.uuid4().hex + '.tmp')
            try:
                with temporary.open('x', encoding='utf-8') as target:
                    json.dump(value, target, ensure_ascii=False)
                    target.flush()
                    os.fsync(target.fileno())
                os.replace(str(temporary), str(path))
            finally:
                if temporary.exists():
                    temporary.unlink()
            return dict(value, source='user')

    def delete(self, name):
        with self.lock:
            if name in BUILTINS:
                raise _invalid('Built-in skills cannot be removed')
            path = self._path(name)
            try:
                path.unlink()
            except FileNotFoundError:
                raise BackendError('skill_not_found', 'Skill does not exist', 404) from None
            return {'deleted': name}

    def expand(self, prompt):
        if not prompt.strip().startswith('/'):
            return prompt, None
        # Preserve multiline task input and support pasted slash commands.
        parts = prompt.strip().split(None, 1)
        name = parts[0][1:]
        if not NAME.fullmatch(name) or name in RESERVED:
            return prompt, None
        try:
            skill = self.get(name)
        except BackendError as error:
            if error.kind == 'skill_not_found':
                return prompt, None
            raise
        argument = parts[1] if len(parts) > 1 else ''
        expanded = skill['prompt'].replace('{input}', argument)
        return expanded, name
