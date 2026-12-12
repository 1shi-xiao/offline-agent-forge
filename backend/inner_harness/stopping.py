"""Advisory loop hygiene. Repetition never imposes a total-work limit."""
import hashlib
import json


class RepeatReminder:
    """Per-user-turn exact-call chain, independently implemented from DSH's idea."""
    def __init__(self):
        self._key = None
        self._count = 0

    def observe(self, name, arguments):
        try:
            parsed = json.loads(arguments) if isinstance(arguments, str) else arguments
            canonical = json.dumps(parsed, sort_keys=True, ensure_ascii=False,
                                   allow_nan=False, separators=(',', ':'))
        except (ValueError, TypeError, RecursionError):
            canonical = str(arguments)
        key = hashlib.sha256((name + '\0' + canonical).encode('utf-8')).digest()
        self._count = self._count + 1 if key == self._key else 1
        self._key = key
        if self._count not in (3, 5, 8):
            return None
        return {'count': self._count, 'toolName': name[:128],
                'text': ('[工作台运行提醒] 同一工具和完全相同的参数已连续调用 %d 次。'
                         '请检查上一次结果；任务未完成时尝试不同方法或参数，已有足够证据时总结结果。'
                         '这是建议性提醒，不会按次数中断任务。' % self._count)}
