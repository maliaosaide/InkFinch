"""Mac 控制台窗口的单次请求入口。每个动作只在标准输出写一份 JSON，失败也只是一句中文。

动作名和值都由 Swift 校验后传入，这里再校验一次；登录项与通知权限完全由应用自己处理。
读取只走已核对归属的回环接口，写入只发给实际运行的后台且绝不重试。
令牌只出现在发往本机的请求里，永远不会进入结果；错误里不带路径、凭据或异常文字。
"""

import http.client
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

from . import mac_control as control

HOSTS = ('claude', 'pi', 'omp', 'dsh', 'codex')
PROVIDERS = ('qwen', 'deepseek')
SERVICE_ACTIONS = ('install', 'start', 'stop', 'restart')
UNAVAILABLE = '后台服务暂不可用，请稍后重试'
FAILED = '本机请求未完成，请检查服务和 Python 环境'
HOME = str(Path.home()) + '/'
# 请求头里的 Bearer、查询串里的 token、以及足够长的十六进制串（控制台令牌、管理令牌、设备密钥）都视为凭据。
SECRET = re.compile(r'bearer\s+\S+|token=[^&\s]+|[0-9a-fA-F]{32,}', re.IGNORECASE)
UNSAFE = (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError, http.client.HTTPException)


class Failure(Exception):
    """给窗口看的失败：只有一句固定的中文。"""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


def _local(path, body=None):
    """本机控制台的 JSON 接口。端口已核对归属，令牌只拼进请求路径。"""
    cfg, port = control.running_config()
    path += '?token=' + quote(cfg['token'], safe='')
    return control.send(port, path, body) if body is not None else control.send(port, path)


def _legacy():
    """0.7 等旧后台没有管理接口：改用只读的回环接口取概要，由调用方标记为不兼容。"""
    result = {'server': _local('/api/server')}
    try:
        board = _local('/api/board')
    except UNSAFE:
        board = {}
    if 'phoneAge' in board:
        result['server']['phoneAge'] = board['phoneAge']
    if isinstance(board.get('rows'), list):
        result['server']['sessionCount'] = len(board['rows'])
    for key in ('revision', 'collectError'):
        if key in board:
            result[key] = board[key]
    return result


def snapshot():
    state = control.snapshot(summary=False)
    # 版本判定始终按正在运行的这份 App 副本计算，不采用后台自报的发布状态。
    result = {'service': state['service'], 'compatible': False, 'server': None, 'voice': None,
              'integrations': [], 'release': control._update_status()}
    if state['service'] != 'online':
        return result
    try:
        data = control.admin_request('')
        if not isinstance(data, dict):
            raise ValueError('管理接口响应无效')
    except UNSAFE as error:
        older = isinstance(error, control.RequestFailed) and error.status == 404
        note = '后台服务版本较旧，请先更新；看板与日志仍可查看' if older else '后台管理接口不可用，请更新或重启后台服务'
        try:
            return dict(result, note=note, **_legacy())
        except UNSAFE:
            return dict(result, service='unavailable', note=note)
    result['compatible'] = True
    for key in ('server', 'integrations', 'voice', 'revision', 'collectError'):
        if key in data:
            result[key] = data[key]
    return result


def board():
    data = _local('/api/board')
    if not isinstance(data, dict) or not isinstance(data.get('rows'), list):
        raise Failure('看板数据格式无效')
    # 兼容不同版本的本机看板，子页面只接收展示字段，不能拿到任何投递引用。
    result = {key: data[key] for key in ('phoneAge', 'revision', 'collectError') if key in data}
    private = {'conversationKey', 'reply', 'replyRef', 'turnRevision', 'token'}
    if not all(isinstance(row, dict) for row in data['rows']):
        raise Failure('看板数据格式无效')
    result['rows'] = [{k: v for k, v in row.items() if k not in private} for row in data['rows']]
    return result


def _lines(lines):
    if not isinstance(lines, list):
        return []
    return [SECRET.sub('<已隐藏>', str(line).replace(HOME, '~/'))[:400] for line in lines]


def logs():
    data = _local('/api/logs')
    if not isinstance(data, dict):
        raise Failure('日志数据格式无效')
    # 接口还会返回日志文件的本机路径，这里只保留用户可见的行。
    return {'out': _lines(data.get('out')), 'err': _lines(data.get('err'))}


def poll(value):
    if not re.fullmatch(r'[0-9]{1,3}', value) or not 5 <= int(value) <= 120:
        raise Failure('轮询间隔必须是 5 到 120 之间的整数')
    return {'pollSec': _local('/api/config', {'pollSec': int(value)})['pollSec']}


def voice(action, value):
    if action == 'pair':
        pair = control.voice_request('pair')
        result = {key: pair[key] for key in ('code', 'fingerprint', 'expires')}
        result['lan'] = pair.get('lan', [])
        return result
    if action == 'installModel':
        return control.voice_request('install')
    if action == 'revoke':
        if not re.fullmatch(r'dev_[0-9a-fA-F]{16}', value):
            raise Failure('设备标识无效')
        return control.voice_request('revoke', value)
    if action == 'provider':
        if value not in PROVIDERS:
            raise Failure('识别引擎只认 qwen / deepseek')
        return control.voice_request('provider', value)
    return control.voice_request('cancel')


def integration(value):
    if value not in HOSTS:
        raise Failure('不支持的接入')
    row = control.admin_request('/integrations/' + value, {})
    if not isinstance(row, dict):
        raise Failure(UNAVAILABLE)
    return row


def service(action):
    result = control.manage(action)
    # 只回传实际观察到的状态；没有按预期变化时 manage 会附上说明，这里原样带出。
    out = {'service': result['service']}
    if result.get('note'):
        out['note'] = result['note']
    return out


def _rejected(error):
    """后台的拒绝原因：有可展示的中文说明就用它；整个管理接口缺失说明后台太旧。"""
    if error.detail:
        return error.detail
    if error.status == 404:
        return '后台服务版本较旧，请先更新后再操作'
    return {409: '操作未完成，请稍后重试',
            500: '后台操作失败，请检查安装位置和权限'}.get(error.status, '后台管理请求未完成，请稍后重试')


SIMPLE = {'snapshot': snapshot, 'board': board, 'logs': logs,
          'pair': lambda: voice('pair', None), 'cancelPair': lambda: voice('cancel', None),
          'installModel': lambda: voice('installModel', None),
          **{action: (lambda a=action: service(a)) for action in SERVICE_ACTIONS}}
VALUED = {'poll': poll, 'revoke': lambda value: voice('revoke', value),
          'provider': lambda value: voice('provider', value), 'integration': integration}


def dispatch(action, value=None):
    """动作名本身就是授权：Swift 只在操作者明确操作后传入，这里不接受任何其他指令。"""
    if action in SIMPLE and value is None:
        handler = SIMPLE[action]
    elif action in VALUED and value is not None:
        handler = lambda: VALUED[action](value)
    else:
        raise Failure('不支持的控制台操作')
    try:
        return handler()
    except Failure:
        raise
    except control.OfflineError:
        raise Failure('后台服务未运行，请先启动服务') from None
    except control.RequestFailed as error:
        raise Failure(_rejected(error)) from None
    except UNSAFE:
        raise Failure('服务操作失败，请检查安装及登录项权限' if action in SERVICE_ACTIONS else UNAVAILABLE) from None


def run(args):
    """进程入口：成败都只写一行 JSON 到标准输出，退出码保持 0，窗口才能读到失败说明。"""
    real, sys.stdout = sys.stdout, sys.stderr   # 动作执行期间的任何意外输出都不混进结果
    try:
        try:
            if not 1 <= len(args) <= 2:
                raise Failure('控制台请求参数无效')
            text = json.dumps(dispatch(*args))
        except Failure as error:
            text = json.dumps({'error': error.message})
        except Exception:
            text = json.dumps({'error': FAILED})
        print(text, file=real, flush=True)
    finally:
        sys.stdout = real
    return 0
