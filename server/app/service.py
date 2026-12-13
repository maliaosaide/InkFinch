"""网页控制台与 Mac 菜单共用的 launchd 服务标识、查询和命令。"""

import os
import subprocess
from pathlib import Path

LABEL = 'com.agentdesk.server'
PLIST = Path.home() / 'Library/LaunchAgents' / f'{LABEL}.plist'


def launchd_status():
    out = subprocess.run(['/bin/launchctl', 'list'], capture_output=True, text=True,
                         timeout=5, check=True).stdout
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[2] == LABEL:
            return {'label': LABEL, 'loaded': True,
                    'pid': int(parts[0]) if parts[0].isdigit() else None, 'lastExit': parts[1]}
    return {'label': LABEL, 'loaded': False, 'pid': None, 'lastExit': None}


def command(action):
    domain = f'gui/{os.getuid()}'
    job = f'{domain}/{LABEL}'
    if action == 'start':
        return ['/bin/launchctl', 'bootstrap', domain, str(PLIST)]
    if action == 'restart':
        return ['/bin/launchctl', 'kickstart', '-k', job]
    if action == 'stop':
        return ['/bin/launchctl', 'bootout', job]
    raise ValueError('未知服务操作')
