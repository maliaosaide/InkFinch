"""各采集器共用的进度和待处理请求。只传工具名和不透明的请求标识，不传选项、命令或参数。"""

import re
from hashlib import sha256


_PHASES = {'choice': '需要你选择', 'approval': '需要你确认', 'input': '需要你输入'}


def activity(started=0, phase='正在处理任务', *, tool='', completed=None, prompt=None):
    if tool:
        phase = '正在调用工具'
        if isinstance(tool, str) and re.fullmatch(r'[\w.:-]{1,64}', tool):
            phase += ' · ' + tool
    progress = {'phase': phase, 'startedAt': started or 0}
    if completed is not None:
        progress['completedTools'] = completed
    fields = {'progress': progress}
    if prompt:
        kind, scope, request = prompt
        progress['phase'] = _PHASES[kind]
        digest = sha256(f'{scope}\0{request}'.encode()).hexdigest()[:32]
        fields.update(state='waiting', attentionKind=kind, attentionId=digest, finishedAt=0)
    return fields
