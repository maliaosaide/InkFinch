"""Mac 随包服务与源码安装共用的发布身份和更新判定。仅用标准库，兼容系统 Python。"""

from __future__ import annotations

import ast
import hashlib
import json
import plistlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

MARKER = 'release.json'
EXIT_BLOCKED = 3
MANAGED = ('app', 'web', 'integrations', 'requirements.txt', 'requirements-asr.txt', 'scripts/setup-asr.sh')
DEFAULT_RUNTIME = Path.home() / '.local/share/inkfinch'
DEFAULT_BUNDLED = Path.home() / 'Applications/InkFinch.app/Contents/Resources/server'


def _version(path):
    # 不导入旧服务：既不能执行它，也不能把旧的版本常量留在模块缓存中。
    try:
        tree = ast.parse(path.read_text(encoding='utf-8'))
    except (SyntaxError, ValueError, OSError):
        return None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'VERSION' for t in node.targets):
            value = getattr(node.value, 'value', None)
            if isinstance(value, str) and re.fullmatch(r'\d+\.\d+\.\d+', value):
                return value
    return None


def _digest(root):
    """只覆盖发布文件。运行时生成的缓存、设备、模型、宿主插件与虚拟环境不进入摘要。"""
    digest = hashlib.sha256()
    for name in MANAGED:
        base = root / name
        if base.is_symlink() or base.parent.is_symlink():
            raise ValueError('受管理路径不能是符号链接')
        for path in sorted(base.rglob('*')) if base.is_dir() else [base]:
            rel = path.relative_to(root)
            if '__pycache__' in rel.parts or path.name == '.DS_Store':
                continue
            if path.is_symlink():
                raise ValueError('服务内有符号链接，无法核对内容')
            if path.is_file():
                digest.update(rel.as_posix().encode() + b'\0' + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def identity(root):
    version = _version(root / 'app/config.py')
    actual = _digest(root)
    marker = root / MARKER
    if not marker.exists() and not marker.is_symlink():
        # 0.7 及更早的安装没有清单；仍然要识别同版本不同代码，不能当作首次安装。
        return {'version': version, 'buildId': None, 'digest': actual}
    if marker.is_symlink():
        raise ValueError('版本清单不能是符号链接')
    saved = json.loads(marker.read_text(encoding='utf-8'))
    if (not isinstance(saved, dict) or saved.get('version') != version or not version
            or saved.get('digest') != actual or not str(saved.get('buildId', '')).isdigit()):
        raise ValueError('服务内容与发布清单不符')
    return {'version': version, 'buildId': str(saved['buildId']), 'digest': actual}


def _app_build(plist, version):
    info = plistlib.loads(Path(plist).read_bytes())
    build = str(info.get('CFBundleVersion', ''))
    if info.get('CFBundleShortVersionString') != version or not build.isdigit():
        raise ValueError('App 与后台版本或构建号不一致')
    return build


def _repo_sources(root):
    server = root / 'server'
    for path in sorted((server / 'app').glob('*.py')):
        yield path, path.relative_to(server)
    for path in sorted((server / 'web').iterdir()):
        if path.suffix in ('.css', '.js', '.html', '.svg'):
            yield path, path.relative_to(server)
    for name in ('requirements.txt', 'requirements-asr.txt'):
        yield server / name, Path(name)
    yield root / 'scripts/setup-asr.sh', Path('scripts/setup-asr.sh')
    tools = root / 'tools'
    dsh = json.loads((tools / 'dsh/package.json').read_text(encoding='utf-8'))
    for host, files in {
        'claude': ('.claude-plugin/plugin.json', 'hooks/hooks.json', 'hooks/register.ts'),
        'pi': ('inkfinch.ts',),
        'omp': ('inkfinch.ts',),
        'dsh': ('package.json', 'install.mjs', *dsh['files']),
        'vscode': ('package.json', *(p.name for p in sorted((tools / 'vscode').glob('*.js')))),
    }.items():
        for name in files:
            if Path(name).is_absolute() or '..' in Path(name).parts:
                raise ValueError('插件清单有非法路径')
            yield tools / host / name, Path('integrations') / host / name


def build_payload(repo, dest):
    """在全新目录中制作相同的服务副本，供 App 构建或源码安装。"""
    repo, dest = Path(repo), Path(dest)
    dest.mkdir(mode=0o700)
    for source, name in _repo_sources(repo):
        if source.is_symlink() or not source.is_file():
            raise ValueError(f'缺少发布文件：{name}')
        out = dest / name
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, out)
        if out.read_bytes() != source.read_bytes():
            raise ValueError(f'复制校验失败：{name}')
    for name in ('app/main.py', 'app/management.py', 'app/release.py', 'app/console.py', 'app/mac_control.py',
                 'app/mac_notify.py', 'web/index.html', 'web/server.html',
                 'web/board.js', 'web/reply.js', 'web/server.js', 'web/app.css', 'integrations/vscode/extension.js'):
        if not (dest / name).is_file():
            raise ValueError(f'缺少发布文件：{name}')
    subprocess.run([sys.executable, '-I', '-B', str(repo / 'scripts/build-vscode-extension.py'),
                    '--output-dir', str(dest / 'integrations/vscode')], check=True, stdout=subprocess.DEVNULL)
    version = _version(dest / 'app/config.py')
    build = _app_build(repo / 'macos/Info.plist', version)
    data = {'version': version, 'buildId': build, 'digest': _digest(dest)}
    (dest / MARKER).write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
    return identity(dest)


def copy_payload(source, dest):
    """只复制已经核验的随包文件，不把 Mac 通知入口或本机状态混入服务。"""
    expected = identity(source)
    if not expected['buildId'] or _app_build(source.parent.parent / 'Info.plist', expected['version']) != expected['buildId']:
        raise ValueError('安装包缺少匹配的服务清单')
    dest.mkdir(mode=0o700)
    for name in (*MANAGED, MARKER):
        target, original = dest / name, source / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if original.is_dir():
            shutil.copytree(original, target, ignore=shutil.ignore_patterns('__pycache__'))
        else:
            shutil.copy2(original, target)
    if identity(dest) != expected:
        raise ValueError('暂存文件与安装包不一致')
    return expected


def status(runtime=None, bundled=None, plist=None):
    """菜单、管理 API、安装器均用这项判定。无清单的旧 App 只诊断，不允许覆盖。"""
    current = Path(runtime or DEFAULT_RUNTIME)
    candidate = Path(bundled or DEFAULT_BUNDLED)
    report = {'version': None, 'buildId': None, 'bundledVersion': None, 'bundledBuildId': None}

    def result(state, detail):
        return dict(report, state=state, detail=detail)

    try:
        installed = identity(current)
    except (OSError, ValueError):
        return result('blocked', '运行目录已被修改或清单损坏，未覆盖。请先备份并核对。')
    report.update(version=installed['version'], buildId=installed['buildId'], digest=installed['digest'][:12])
    if not installed['version'] and any((current / name).exists() for name in MANAGED):
        return result('blocked', '已有服务文件但版本无法识别，未覆盖。')
    try:
        incoming = identity(candidate)
        version, new = installed['version'], incoming['version']
        report.update(bundledVersion=new, bundledBuildId=incoming['buildId'], bundledDigest=incoming['digest'][:12])
        if not new:
            return result('unavailable', '未找到可用的随附服务。')
        if version and tuple(map(int, new.split('.'))) < tuple(map(int, version.split('.'))):
            return result('blocked', f'随附版本 {new} 低于本机 {version}，已阻止降级。')
        if version == new and installed['digest'] != incoming['digest']:
            return result('blocked', f'同为 {version}，但服务内容不同，已阻止覆盖。')
        if not incoming['buildId'] or _app_build(plist or candidate.parent.parent / 'Info.plist', new) != incoming['buildId']:
            return result('unavailable', '安装包与服务清单不匹配。')
    except (OSError, ValueError, plistlib.InvalidFileException):
        return result('unavailable', '无法核验随附服务，请检查安装包。')
    if version == new:
        return result('current', '运行文件与随附服务一致。')
    return result('upgrade', f'可从 {version} 更新到 {new}。' if version else f'可安装 {new}。')


if __name__ == '__main__':
    # 构建脚本只传入项目根目录和暂存中的 Resources/server。
    if len(sys.argv) != 3:
        raise SystemExit('用法：release.py 项目根目录 全新输出目录')
    print(json.dumps(build_payload(*sys.argv[1:])))
