"""菜单栏本机管理入口。只回传状态和会话数量，不把凭据或回复写到管道。"""

import hmac
import http.client
import json
import re
import subprocess
import time
from collections import Counter
from pathlib import Path
from urllib.parse import quote

from . import service
from .config import CONFIG, voice_dir


def management_token():
    """复用服务私有密钥做用途隔离；与会话标识、手机令牌及旧看板链接都不通用。"""
    key = bytes.fromhex((voice_dir() / 'secret').read_text(encoding='ascii'))
    if len(key) != 32:
        raise OSError('本机管理密钥无效')
    return hmac.digest(key, b'inkfinch:local-management:v1', 'sha256').hex()


class OfflineError(OSError):
    """只有明确未加载后台时，独立 CLI 才能走离线维护。"""


class RequestFailed(OSError):
    """后台明确拒绝了这次请求。detail 只保留后台给出的简短中文说明，没有就为 None。"""

    def __init__(self, status, detail=None):
        super().__init__(f'后台管理请求未完成（{status}）')
        self.status = status
        self.detail = detail


def shown_detail(body):
    """4xx/5xx 响应里的 detail 只有在是不含路径、凭据和异常文字的简短中文说明时才回显给窗口。"""
    try:
        detail = json.loads(body).get('detail')
    except (ValueError, TypeError, AttributeError):
        return None
    if (not isinstance(detail, str) or not 0 < len(detail) <= 200
            or not re.search(r'[\u4e00-\u9fff]', detail)
            or re.search(r'[/\\]|Errno|Traceback|\w*Error\b|token|Bearer', detail, re.IGNORECASE)):
        return None
    return detail


def running_config():
    """已核对归属的回环端口和本机配置。只读，不调用会初始化新配置的 load_config。"""
    job = service.launchd_status()
    if not job['loaded']:
        raise OfflineError('未加载墨雀后台')
    cfg = json.loads(CONFIG.read_text(encoding='utf-8'))
    port = int(cfg['port'])
    if not job['pid'] or not _probe(job['pid'], port):
        raise OSError('墨雀后台尚未就绪')
    return cfg, port


def admin_request(endpoint, params=None):
    """Mac 菜单和 CLI 仅向实际运行的后台交付管理请求，不跟随重定向或重试写入。"""
    _, port = running_config()
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=60)
    try:
        headers = {'Authorization': 'Bearer ' + management_token()}
        body = None
        if params is not None:
            headers['Content-Type'] = 'application/json'
            body = json.dumps(dict(params, confirm=True)).encode('utf-8')
        conn.request('POST' if body else 'GET', '/api/manage' + endpoint, body, headers)
        response = conn.getresponse()
        if response.status != 200:
            raise RequestFailed(response.status, shown_detail(response.read()))
        return json.loads(response.read())
    finally:
        conn.close()


def send(port, path, body=None, timeout=15):
    """回环控制台的 JSON 接口。带请求体即一次写入：不跟随重定向，也不重试。"""
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=timeout)
    try:
        headers = {'Content-Type': 'application/json'} if body is not None else {}
        conn.request('POST' if body is not None else 'GET', path,
                     None if body is None else json.dumps(body).encode('utf-8'), headers)
        response = conn.getresponse()
        if response.status != 200:
            raise RequestFailed(response.status, shown_detail(response.read()))
        return json.loads(response.read())
    finally:
        conn.close()


def voice_request(action='status', value=None):
    if action == 'status' and value is None:
        return admin_request('/voice')
    if action in ('pair', 'cancel', 'install') and value is None:
        params = {}
    elif action == 'provider' and value in ('qwen', 'deepseek'):
        params = {'provider': value}
    elif action == 'revoke' and value:
        params = {'deviceId': value}
    else:
        raise ValueError('未知语音管理操作')
    return admin_request('/voice/' + action, params)


def _get(port, path, timeout):
    # 仅访问本机，不用环境代理，也不跟随重定向。
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=timeout)
    try:
        conn.request('GET', path)
        response = conn.getresponse()
        if response.status != 200:
            raise OSError('服务不可用')
        return response.read()
    finally:
        conn.close()


def _probe(pid, port):
    # 不能仅看端口是否有响应：其他程序也可能单独占用同端口的回环地址。
    owners = subprocess.run(['/usr/sbin/lsof', '-nP', f'-iTCP:{port}', '-sTCP:LISTEN', '-Fp'],
                            capture_output=True, text=True, timeout=3, check=True).stdout.splitlines()
    return {line for line in owners if line.startswith('p')} == {f'p{pid}'} and _get(port, '/healthz', 2) == b'ok'


def _rows(port, token):
    return json.loads(_get(port, '/api/board?token=' + quote(token, safe=''), 6))


def snapshot(summary=True):
    job = service.launchd_status()
    if not job['loaded']:
        return {'service': 'stopped' if service.PLIST.is_file() else 'missing'}
    unavailable = {'service': 'unavailable'}
    if not job['pid']:
        return unavailable
    try:
        # 不调用会初始化新配置的 load_config，读取失败也不能重置配对。
        cfg = json.loads(CONFIG.read_text(encoding='utf-8'))
        port = int(cfg['port'])
        if not 1 <= port <= 65535 or not _probe(job['pid'], port):
            return unavailable
    except (OSError, KeyError, ValueError, TypeError, subprocess.SubprocessError, http.client.HTTPException):
        return unavailable
    result = {'service': 'online', 'port': port}
    if summary:
        try:
            data = _rows(port, cfg['token'])
            result['counts'] = Counter(row['kind'] for row in data['rows'])
            result['phoneAge'] = data.get('phoneAge')
        except (OSError, KeyError, ValueError, TypeError, http.client.HTTPException):
            result['note'] = '服务正在运行，会话统计暂不可用'
    return result


def _update_status():
    """按正在操作的 App 副本判断，未运行服务时也能发现降级风险。"""
    from . import release

    payload = Path(__file__).resolve().parents[1]
    runtime = Path.home() / '.local/share/inkfinch'
    try:
        return release.status(runtime=runtime, bundled=payload)
    except (ValueError, OSError):
        return {'state': 'unavailable', 'detail': '无法验证服务版本，请检查安装包'}


def manage(action):
    if action == 'probe':
        return snapshot(summary=False)
    if action in ('status', 'install'):
        update = _update_status()
        if action == 'status' or update['state'] in ('blocked', 'unavailable'):
            result = snapshot()
            result['updateState'] = update['state']
            if update['state'] in ('blocked', 'unavailable'):
                result['note'] = update['detail'] or '无法验证随附服务，已阻止覆盖'
            return result
        script = Path(__file__).resolve().parents[2] / 'scripts/install-server.sh'
        cmd = ['/bin/bash', str(script)]
    else:
        cmd = service.command(action)
    try:
        # 安装器对下载和启动分别限时，自行回滚。不能在换入文件中途强杀整个事务。
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=None if action == 'install' else 15)
    except subprocess.CalledProcessError as error:
        if action != 'install':
            raise
        from . import release
        note = ('版本或内容发生了变化，已阻止覆盖' if error.returncode == release.EXIT_BLOCKED
                else '服务安装未完成，请检查安装包与运行环境')
        return dict(snapshot(), note=note)
    expected = 'stopped' if action == 'stop' else 'online'
    deadline = time.monotonic() + 12
    while True:
        current = snapshot(summary=False)
        if current['service'] == expected:
            return snapshot() if expected == 'online' else current
        if time.monotonic() >= deadline:
            return dict(current, note='服务状态未按预期变化，请检查服务日志')
        time.sleep(0.3)
