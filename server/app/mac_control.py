"""菜单栏本机管理入口。只回传状态和会话数量，不把凭据或回复写到管道。"""

import http.client
import json
import subprocess
import time
from collections import Counter
from pathlib import Path
from urllib.parse import quote

from . import service
from .config import CONFIG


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
    return json.loads(_get(port, '/api.json?token=' + quote(token, safe=''), 6))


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


def manage(action):
    if action in ('status', 'probe'):
        return snapshot(summary=action == 'status')
    if action == 'install':
        script = Path(__file__).resolve().parents[2] / 'scripts/install-server.sh'
        cmd = ['/bin/bash', str(script)]
    else:
        cmd = service.command(action)
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   timeout=240 if action == 'install' else 15)
    expected = 'stopped' if action == 'stop' else 'online'
    deadline = time.monotonic() + 12
    while True:
        current = snapshot(summary=False)
        if current['service'] == expected:
            return snapshot() if expected == 'online' else current
        if time.monotonic() >= deadline:
            return dict(current, note='服务状态未按预期变化，请检查服务日志')
        time.sleep(0.3)
