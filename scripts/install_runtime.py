"""本机安装事务：先核对发布身份和暂存文件，再停服；健康检查失败恢复旧负载和运行状态。"""

import fcntl
import hashlib
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'server'))
from app import config, mac_control, release, service


def _wait_for(check, timeout):
    deadline = time.monotonic() + timeout
    while not check():
        if time.monotonic() >= deadline:
            raise TimeoutError('服务状态未按预期变化')
        time.sleep(0.25)


def _stop():
    subprocess.run(service.command('stop'), check=True, timeout=15)
    _wait_for(lambda: not service.launchd_status()['loaded'], 8)


def _start():
    subprocess.run(service.command('start'), check=True, timeout=15)

    def online():
        pid = service.launchd_status().get('pid')
        try:
            cfg = json.loads(config.CONFIG.read_text(encoding='utf-8'))
            return pid and mac_control._probe(pid, int(cfg['port']))
        except (OSError, KeyError, ValueError, subprocess.SubprocessError):
            return False

    _wait_for(online, 20)


def _job(runtime):
    logs = Path.home() / 'Library/Logs'
    logs.mkdir(parents=True, exist_ok=True)
    return {'Label': service.LABEL, 'ProgramArguments': [str(runtime / 'venv/bin/python'), '-m', 'app.main'],
            'WorkingDirectory': str(runtime), 'RunAtLoad': True, 'KeepAlive': True,
            'EnvironmentVariables': {'PATH': '/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin'},
            'StandardOutPath': str(logs / 'agentdesk.log'), 'StandardErrorPath': str(logs / 'agentdesk.err')}


def _dependencies(runtime, backup):
    """只有依赖变动才备份虚拟环境。保留原路径，避免 pip 等入口的 shebang 指向暂存区。"""
    venv = runtime / 'venv'
    req = runtime / 'requirements.txt'
    marker = runtime / '.req'
    wanted = hashlib.sha256(req.read_bytes()).hexdigest()
    if (venv / 'bin/python').is_file() and marker.is_file() and marker.read_text().strip() == wanted:
        return
    if venv.exists():
        shutil.copytree(venv, backup / 'venv-copy', symlinks=True)
        (backup / 'venv-copy').rename(backup / 'venv')
    if marker.exists():
        marker.rename(backup / '.req')
    if not (venv / 'bin/python').is_file():
        subprocess.run([sys.executable, '-m', 'venv', str(venv)], check=True, timeout=90)
    subprocess.run([str(venv / 'bin/python'), '-m', 'pip', 'install', '-q', '-r', str(req)],
                   check=True, timeout=600)
    marker.write_text(wanted + '\n')


def activate(runtime, payload, expected):
    """只换入清单中的目录。备份不放在自动清理的暂存目录里。"""
    plist = service.PLIST
    job = _job(runtime)
    if plist.exists():
        previous = plistlib.loads(plist.read_bytes())
        if any(previous.get(k) != job[k] for k in ('Label', 'ProgramArguments', 'WorkingDirectory')):
            raise ValueError('检测到自定义后台启动配置，未覆盖')
    for path in (plist, runtime / 'scripts', runtime / 'backups', runtime / 'venv', runtime / '.req'):
        if path.is_symlink():
            raise ValueError('安装目标包含符号链接，未覆盖')
    (runtime / 'backups').mkdir(mode=0o700, exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix='service-', dir=runtime / 'backups'))
    print('安装备份：', backup, flush=True)
    was_loaded = service.launchd_status()['loaded']
    had_env, had_req = (runtime / 'venv').exists(), (runtime / '.req').exists()
    created_job = False
    changed = []
    if was_loaded:
        _stop()
    try:
        for name in (*release.MANAGED, release.MARKER):
            dst, old = runtime / name, backup / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.exists():
                old.parent.mkdir(parents=True, exist_ok=True)
                dst.rename(old)
            changed.append(name)
            (payload / name).rename(dst)
        _dependencies(runtime, backup)
        if release.identity(runtime) != expected:
            raise ValueError('换入后的服务与发布清单不一致')
        if not plist.exists():
            plist.parent.mkdir(parents=True, exist_ok=True)
            with plist.open('xb') as stream:
                created_job = True
                plistlib.dump(job, stream)
        _start()
    except BaseException:
        if service.launchd_status()['loaded']:
            _stop()
        if created_job:
            plist.rename(backup / 'failed.plist')
        for name, existed in (('venv', had_env), ('.req', had_req)):
            if not existed or (backup / name).exists():
                changed.append(name)
        for name in reversed(changed):
            dst, old = runtime / name, backup / name
            if dst.exists():
                (payload / name).parent.mkdir(parents=True, exist_ok=True)
                dst.rename(payload / name)
            if old.exists():
                old.rename(dst)
        if was_loaded:
            _start()
        raise


def install(root, runtime):
    if runtime.is_symlink():
        raise ValueError('运行目录不能是符号链接')
    runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
    if runtime.stat().st_uid != os.getuid() or runtime.stat().st_mode & 0o022:
        raise PermissionError('运行目录权限不安全')
    # 保护检查到换入之间的整个事务，两个菜单或命令行不能交叉安装。
    with (runtime / '.install.lock').open('a') as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        with tempfile.TemporaryDirectory(dir=runtime, prefix='.stage-') as tmp:
            payload = Path(tmp) / 'server'
            if (root / 'tools').is_dir():
                plist = root / 'macos/Info.plist'
                expected = release.build_payload(root, payload)
            else:
                plist = root.parent / 'Info.plist'
                expected = release.copy_payload(root / 'server', payload)
            report = release.status(runtime, payload, plist)
            if report['state'] not in ('current', 'upgrade'):
                print(report['detail'], file=sys.stderr)
                return release.EXIT_BLOCKED
            activate(runtime, payload, expected)
            print(f"墨雀后台 {expected['version']}（构建 {expected['buildId']}）已启动并通过健康检查。")
            return 0


if __name__ == '__main__':
    try:
        sys.exit(install(ROOT, release.DEFAULT_RUNTIME))
    except BlockingIOError:
        raise SystemExit('另一项安装正在进行，请稍后再试。') from None
    except (OSError, ValueError, subprocess.SubprocessError, plistlib.InvalidFileException) as error:
        raise SystemExit(f'安装失败：{error}') from None
