"""宿主集成管理：Claude Code Mod、pi 扩展、DSH 桌面版插件、Codex 设置和 VS Code 扩展的磁盘安装状态。

status() 只核对磁盘上的文件，不推断宿主是否已加载。apply() 只用服务随附的资源做一次安装、
更新或修复：旧版先备份到 ~/.local/share/inkfinch/backups/，不覆盖来源不明或被改过的副本，
不降级。VS Code 扩展只做检测并给出安装方法，不代为安装。Codex 由 codex_setup 负责。
环回、串行、鉴权和用户确认由调用方负责。
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import stat
import tempfile
from hashlib import sha256
from pathlib import Path

from .config import VERSION

HOSTS = ('claude', 'pi', 'omp', 'dsh', 'codex', 'vscode')
NAMES = {'claude': 'Claude Code', 'pi': 'pi', 'omp': 'OMP（Oh My Pi）', 'dsh': 'DSH 桌面版',
         'codex': 'Codex 桌面版', 'vscode': 'VS Code'}
STATES = ('ready', 'missing', 'outdated', 'repair', 'conflict', 'unavailable')
ACTIONS = {'missing': '安装', 'outdated': '更新', 'repair': '修复'}
# 只给安装方法、不代为安装的宿主：任何状态下 action 都是 None。
GUIDANCE_ONLY = frozenset({'vscode'})
KEYS = ('id', 'name', 'installed', 'version', 'availableVersion', 'state', 'detail', 'action')

SERVER_ROOT = Path(__file__).resolve().parent.parent
# 服务随附的资源在 <server>/integrations/<host>；仓库开发时退回到 <repo>/tools/<host>。
REQUIRED = {'claude': '.claude-plugin/plugin.json', 'pi': 'inkfinch.ts', 'omp': 'inkfinch.ts',
            'dsh': 'package.json', 'vscode': 'package.json'}
# 两个原生扩展同名但宿主不同、落点不同，互不复用或互相覆盖。
EXTENSION_TARGETS = {'pi': '.pi/agent/extensions/inkfinch.ts',
                     'omp': '.omp/agent/extensions/inkfinch.ts'}
EXTENSION_LABELS = {'pi': 'pi 扩展', 'omp': 'OMP 扩展'}
CLAUDE_FILES = ('.claude-plugin/plugin.json', 'hooks/hooks.json', 'hooks/register.ts')
# 仓库 v0.5.1 发布的 pi 扩展（tools/pi/inkfinch.ts）。文件本身没有版本号，只能按内容识别。
PI_KNOWN_OLD = {'dc628681262fd4d4be18f1d9aec44adbd17c54dbedd8e2d7e7ff25a369dd2d17': '0.5.1'}
# 0.9.2 随包发布的 OMP 扩展。只认这个确切摘要，用户改过的副本仍按冲突保留。
OMP_KNOWN_OLD = {'7acbe1e8c402f4444f0cf2b698eca20949640ee67da20b674ac294ceeb4e2d37': '0.9.2'}
DSH_NAME = 'dsh-inkfinch'
VSCODE_ID = 'inkfinch.terminal-focus'
VSCODE_APP = Path('/Applications/Visual Studio Code.app')
VERSION_RE = re.compile(r'\d+(?:\.\d+)*(?:[-+][0-9A-Za-z.-]+)?$')


class IntegrationError(Exception):
    """被拒绝或失败的写入。文字可直接展示给用户。"""


# ---------------------------------------------------------------- 通用工具

def _lstat(path):
    try:
        return path.lstat()
    except OSError:
        return None


def _is_dir(st):
    return st is not None and stat.S_ISDIR(st.st_mode)


def _is_file(st):
    return st is not None and stat.S_ISREG(st.st_mode)


def _is_link(st):
    return st is not None and stat.S_ISLNK(st.st_mode)


def _digest(path):
    return sha256(path.read_bytes()).hexdigest()


def _read_json(path):
    try:
        data = json.loads(path.read_bytes().decode('utf-8'))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _version_key(text):
    """语义化版本的排序键；预发布版排在同号正式版之前。认不出返回 None。"""
    if not isinstance(text, str) or not VERSION_RE.fullmatch(text):
        return None
    core, _, pre = text.split('+', 1)[0].partition('-')
    try:
        return tuple(int(n) for n in core.split('.')), (0, pre) if pre else (1, '')
    except ValueError:
        return None


def _compare(installed, available):
    a, b = _version_key(installed), _version_key(available)
    return (a > b) - (a < b)


def _listdir(path):
    try:
        return sorted(path.iterdir())
    except OSError:
        return []


def _safe_name(name):
    return isinstance(name, str) and name not in ('', '.', '..') and not set('/\\') & set(name)


def _resource(host):
    """服务随附的宿主资源目录；没有就返回 None。"""
    base = SERVER_ROOT / 'integrations'
    if not base.exists() and not (SERVER_ROOT / 'release.json').exists() and SERVER_ROOT.name == 'server':
        base = SERVER_ROOT.parent / 'tools'
    folder = base / host
    if not folder.is_symlink() and _is_file(_lstat(folder / REQUIRED[host])):
        return folder
    return None


def _row(host, state, installed=False, version=None, detail='', available=None):
    action = None if host in GUIDANCE_ONLY else ACTIONS.get(state)
    return {'id': host, 'name': NAMES[host], 'installed': installed, 'version': version,
            'availableVersion': available, 'state': state, 'detail': detail, 'action': action}


def _tilde(value):
    """给用户看的文字：自家目录下的位置写成 ~/…（也覆盖 link:/Users/… 这类带前缀的值），不把绝对路径带进展示。"""
    text, home = str(value), str(Path.home()) + '/'
    return text.replace(home, '~/') if home in text else text


def _brief(value, limit=80):
    text = _tilde(value)
    return text if len(text) <= limit else text[:limit - 1] + '…'


def _missing_resource(host):
    return _row(host, 'unavailable', detail=f'服务未随附 {NAMES[host]} 的安装资源，请重新安装墨雀服务')


def _backup_dir(home, host):
    backups = home / '.local/share/inkfinch/backups'
    backups.mkdir(mode=0o700, parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=f'{host}-', dir=backups))


def _stage_files(staged, source, files):
    """把资源文件按相对路径复制到 staged：目录 0700，文件 0600。"""
    for rel in files:
        target = staged / rel
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        shutil.copyfile(source / rel, target)
        target.chmod(0o600)


def _files_state(root, source, files):
    """逐个核对文件：返回（缺失, 内容不同或不是普通文件）。"""
    missing, changed = [], []
    for rel in files:
        st = _lstat(root / rel)
        if st is None:
            missing.append(rel)
        elif not _is_file(st) or _digest(root / rel) != _digest(source / rel):
            changed.append(rel)
    return missing, changed


def _restore(backup, name, root, rename=None):
    """写入失败后把旧版从备份放回原位；放不回去时告诉用户旧版在哪，不掩盖首次失败的原因。"""
    if _lstat(root) is None:
        try:
            (rename or shutil.move)(str(backup / name), str(root))
        except OSError:
            return f'；旧版已移到 {_tilde(backup)}'
    return ''


def _install(home, host, root, source, files):
    """通用的目录型安装：先在同级暂存，旧版移入备份，再原子换入新版。失败时把旧版放回。"""
    backup = staged = None
    moved = False
    try:
        staged = root.parent / f'.{root.name}.{secrets.token_hex(6)}'
        root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        staged.mkdir(mode=0o700)
        _stage_files(staged, source, files)
        if _lstat(root) is not None:
            backup = _backup_dir(home, host)
            shutil.move(str(root), str(backup / root.name))
            moved = True
        os.replace(staged, root)
    except OSError as e:
        note = _restore(backup, root.name, root) if moved else ''
        raise IntegrationError(f'安装失败：{e}{note}') from e
    finally:
        if staged is not None:
            shutil.rmtree(staged, ignore_errors=True)
    return moved, backup


# ---------------------------------------------------------------- Claude Code Mod

def _claude(home):
    source = _resource('claude')
    if source is None:
        return _missing_resource('claude')
    manifest = _read_json(source / '.claude-plugin/plugin.json')
    available = (manifest or {}).get('version')
    if not manifest or manifest.get('name') != 'inkfinch' or _version_key(available) is None:
        return _row('claude', 'unavailable', detail='服务自带的 Claude Code Mod 清单无效')
    root = home / '.claude/skills/inkfinch'
    st = _lstat(root)
    if st is None:
        return _row('claude', 'missing', detail='尚未安装；装到 ~/.claude/skills/inkfinch 后 Claude Code 启动时自动加载',
                    available=available)
    if not _is_dir(st):
        return _row('claude', 'conflict', detail='~/.claude/skills/inkfinch 不是普通目录（可能是链接），未改动',
                    available=available)
    installed = _read_json(root / '.claude-plugin/plugin.json')
    version = (installed or {}).get('version')
    if not installed or installed.get('name') != 'inkfinch' or _version_key(version) is None:
        return _row('claude', 'conflict', detail='~/.claude/skills/inkfinch 里不是可识别的墨雀 Mod，未改动',
                    available=available)
    missing, changed = _files_state(root, source, CLAUDE_FILES)
    order = _compare(version, available)
    if order < 0:
        return _row('claude', 'outdated', True, version, f'已安装 {version}，可更新到 {available}', available)
    if order > 0:
        if missing:
            return _row('claude', 'conflict', True, version,
                        f'已安装的 {version} 比服务自带的 {available} 新但缺少文件，未改动', available)
        return _row('claude', 'ready', True, version, f'已安装 {version}，比服务自带的 {available} 新，保留不降级',
                    available)
    if changed:
        return _row('claude', 'conflict', True, version,
                    f'已安装的 {version} 与服务自带的内容不同（可能被手动修改），未改动', available)
    if missing:
        return _row('claude', 'repair', True, version, '缺少文件：' + '、'.join(missing), available)
    return _row('claude', 'ready', True, version, f'已安装 {version}，磁盘文件与服务自带的一致', available)


def _apply_claude(home):
    row = _claude(home)
    if row['state'] == 'ready':
        return row, '已是最新，无需更改'
    if row['action'] is None:
        raise IntegrationError(row['detail'])
    moved, backup = _install(home, 'claude', home / '.claude/skills/inkfinch', _resource('claude'), CLAUDE_FILES)
    return _verify(_claude(home), 'Claude Code Mod', row['availableVersion'], moved, backup)


# ---------------------------------------------------------------- pi / OMP 扩展

def _extension(home, host):
    source = _resource(host)
    if source is None:
        return _missing_resource(host)
    target = home / EXTENSION_TARGETS[host]
    shown = '~/' + EXTENSION_TARGETS[host]
    st = _lstat(target)
    if st is None:
        return _row(host, 'missing', detail=f'尚未安装；装到 {shown} 后 {host} 启动时自动加载',
                    available=VERSION)
    if not _is_file(st):
        return _row(host, 'conflict', detail=f'{shown} 不是普通文件（可能是链接），未改动',
                    available=VERSION)
    digest = _digest(target)
    if digest == _digest(source / 'inkfinch.ts'):
        return _row(host, 'ready', True, VERSION, f'已安装 {VERSION}，磁盘文件与服务自带的一致', VERSION)
    old = (PI_KNOWN_OLD if host == 'pi' else OMP_KNOWN_OLD).get(digest)
    if old:
        return _row(host, 'outdated', True, old, f'已安装 {old}，可更新到 {VERSION}', VERSION)
    return _row(host, 'conflict', True, None,
                '已安装的 inkfinch.ts 不是服务自带的版本（可能手动修改或来自别处），未改动', VERSION)


def _apply_extension(home, host):
    row = _extension(home, host)
    if row['state'] == 'ready':
        return row, '已是最新，无需更改'
    if row['action'] is None:
        raise IntegrationError(row['detail'])
    source = _resource(host)
    target = home / EXTENSION_TARGETS[host]
    backup = staged = None
    moved = False
    try:
        staged = target.parent / f'.inkfinch.ts.{secrets.token_hex(6)}'
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        shutil.copyfile(source / 'inkfinch.ts', staged)
        staged.chmod(0o600)
        if _lstat(target) is not None:
            backup = _backup_dir(home, host)
            shutil.move(str(target), str(backup / 'inkfinch.ts'))
            moved = True
        os.replace(staged, target)
    except OSError as e:
        note = _restore(backup, 'inkfinch.ts', target) if moved else ''
        raise IntegrationError(f'安装失败：{e}{note}') from e
    finally:
        if staged is not None and _lstat(staged) is not None:
            staged.unlink()
    return _verify(_extension(home, host), EXTENSION_LABELS[host], VERSION, moved, backup)


def _pi(home):
    return _extension(home, 'pi')


def _omp(home):
    return _extension(home, 'omp')


def _apply_pi(home):
    return _apply_extension(home, 'pi')


def _apply_omp(home):
    return _apply_extension(home, 'omp')


# ---------------------------------------------------------------- DSH 桌面版

def _dsh_paths(home):
    # 与 tools/dsh/install.mjs 相同的落点：DSH_HOME 优先，否则 ~/.dsh。
    dsh_home = Path(os.environ['DSH_HOME']) if os.environ.get('DSH_HOME') else home / '.dsh'
    desktop = dsh_home / 'profiles/desktop'
    target = home / '.local/share/inkfinch/plugins' / DSH_NAME
    return desktop / 'package.json', desktop / 'node_modules' / DSH_NAME, target, f'link:{target}'


def _dsh_source():
    """服务自带的 dsh-inkfinch 清单和文件列表；无效返回 (None, None)。"""
    source = _resource('dsh')
    manifest = _read_json(source / 'package.json') if source else None
    files = manifest.get('files') if manifest else None
    if (not manifest or manifest.get('name') != DSH_NAME or _version_key(manifest.get('version')) is None
            or not isinstance(files, list) or not all(_safe_name(f) for f in files)
            or not all(_is_file(_lstat(source / f)) for f in files)):
        return None, None
    return manifest, ['package.json', *files]


def _dsh(home):
    if _resource('dsh') is None:
        return _missing_resource('dsh')
    manifest, files = _dsh_source()
    if manifest is None:
        return _row('dsh', 'unavailable', detail='服务自带的 dsh-inkfinch 清单无效')
    available = manifest['version']
    path_manifest, link, target, spec = _dsh_paths(home)
    st = _lstat(path_manifest)
    if not _is_file(st):
        return _row('dsh', 'unavailable', detail='请先启动一次 DSH 桌面版并完全退出，再回来安装', available=available)
    profile = _read_json(path_manifest)
    try:
        bundles = profile['dsh']['profile']['bundles']
    except (KeyError, TypeError):
        bundles = None
    if (not profile or profile.get('name') != 'dsh-profile-desktop' or not isinstance(bundles, list)
            or not isinstance(profile.get('dependencies', {}), dict)):
        return _row('dsh', 'unavailable', detail='无法识别 DSH 桌面配置', available=available)
    deps = profile.get('dependencies')
    previous = deps.get(DSH_NAME) if isinstance(deps, dict) else None
    link_st, target_st = _lstat(link), _lstat(target)
    # 与 install.mjs 相同的三条拒绝条件。
    if previous and previous != spec:
        return _row('dsh', 'conflict', _is_dir(target_st), available=available,
                    detail=f'desktop 配置里的 {DSH_NAME} 来自其他来源（{_brief(previous)}），未覆盖')
    if link_st is not None and (not _is_link(link_st) or os.readlink(link) != str(target)):
        return _row('dsh', 'conflict', _is_dir(target_st), available=available,
                    detail='node_modules/dsh-inkfinch 不是指向墨雀插件目录的链接，未覆盖')
    if target_st is not None and (not _is_dir(target_st) or previous != spec):
        return _row('dsh', 'conflict', _is_dir(target_st), available=available,
                    detail='插件目录已存在但 desktop 配置没有登记为本服务安装，未覆盖')
    if target_st is None:
        return _row('dsh', 'missing', detail=f'尚未安装；装到 ~/.local/share/inkfinch/plugins/{DSH_NAME} 并登记到 desktop 配置',
                    available=available)
    installed = _read_json(target / 'package.json')
    version = (installed or {}).get('version')
    if not installed or installed.get('name') != DSH_NAME or _version_key(version) is None:
        return _row('dsh', 'conflict', True, None, '插件目录里的 package.json 不是墨雀的 dsh-inkfinch，未覆盖', available)
    linked = _is_link(link_st) and os.readlink(link) == str(target)
    order = _compare(version, available)
    if order < 0:
        return _row('dsh', 'outdated', True, version, f'已安装 {version}，可更新到 {available}', available)
    if order > 0:
        own = installed.get('files')
        complete = (isinstance(own, list) and all(_safe_name(f) for f in own)
                    and all(_lstat(target / f) is not None for f in ['package.json', *own]))
        if complete and linked and DSH_NAME in bundles:
            return _row('dsh', 'ready', True, version, f'已安装 {version}，比服务自带的 {available} 新，保留不降级', available)
        return _row('dsh', 'conflict', True, version, f'已安装的 {version} 比服务自带的新但不完整，未改动', available)
    missing, changed = _files_state(target, _resource('dsh'), files)
    if changed:
        return _row('dsh', 'conflict', True, version, f'已安装的 {version} 与服务自带的内容不同（可能被手动修改），未覆盖', available)
    if missing:
        return _row('dsh', 'repair', True, version, '缺少文件：' + '、'.join(missing), available)
    if not linked or DSH_NAME not in bundles:
        return _row('dsh', 'repair', True, version, 'desktop 配置的链接或登记缺失', available)
    return _row('dsh', 'ready', True, version, f'已安装 {version}，desktop 配置已登记', available)


def _apply_dsh(home):
    row = _dsh(home)
    if row['state'] == 'ready':
        return row, '已是最新，无需更改'
    if row['action'] is None:
        raise IntegrationError(row['detail'])
    source = _resource('dsh')
    _, files = _dsh_source()
    path_manifest, link, target, spec = _dsh_paths(home)
    original = path_manifest.read_bytes()
    profile = json.loads(original)
    if link.parent.is_symlink() or target.parent.is_symlink():
        raise IntegrationError('DSH 插件父目录为链接，未改动')
    backup = staged = temporary = None
    moved = replaced = linked = False
    try:
        # 与 install.mjs 相同的步骤：备份清单，暂存新文件，换入目标，建链接，登记依赖和组合包。
        backup = _backup_dir(home, 'dsh')
        staged = backup / 'new'
        shutil.copyfile(path_manifest, backup / 'package.json')
        staged.mkdir(mode=0o700)
        _stage_files(staged, source, files)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        link.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if _lstat(target) is not None:
            os.rename(target, backup / DSH_NAME)
            moved = True
        os.rename(staged, target)
        replaced = True
        if _lstat(link) is None:
            os.symlink(target, link, target_is_directory=True)
            linked = True
        profile.setdefault('dependencies', {})[DSH_NAME] = spec
        bundles = profile['dsh']['profile']['bundles']
        if DSH_NAME not in bundles:
            bundles.append(DSH_NAME)
        with tempfile.NamedTemporaryFile(dir=path_manifest.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write((json.dumps(profile, indent=2, ensure_ascii=False) + '\n').encode())
        if path_manifest.read_bytes() != original:
            raise OSError('DSH 配置已被其他进程修改')
        os.replace(temporary, path_manifest)
    except OSError as e:
        # 清单是最后一步。写入失败不能留下半装目录，否则下一次会被识别为外来插件。
        if linked and link.is_symlink() and os.readlink(link) == str(target):
            link.unlink()
        if replaced:
            os.rename(target, staged)
        note = _restore(backup, DSH_NAME, target, rename=os.rename) if moved else ''
        raise IntegrationError(f'安装失败：{_brief(e)}{note}') from e
    finally:
        if staged is not None:
            shutil.rmtree(staged, ignore_errors=True)
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return _verify(_dsh(home), 'dsh-inkfinch', row['availableVersion'], moved, backup)


# ---------------------------------------------------------------- VS Code 扩展（只检测）

def _vsix_hint(available, engine):
    """只说文件名和做法，不带本机绝对路径；本机没有 code 命令，所以不推荐命令行安装。"""
    name = f'{VSCODE_ID}-{available}.vsix'
    built = any(_is_file(_lstat(p)) for p in (SERVER_ROOT / 'integrations/vscode' / name,
                                               SERVER_ROOT.parent / 'build' / name))
    where = (f'仓库 build/ 下已有 {name}' if built
             else f'在仓库根目录运行 python3 scripts/build-vscode-extension.py 生成 build/{name}')
    need = f'，需要 VS Code {engine}' if engine else ''
    return f'安装方法：在 Finder 中双击 {name}，或在 VS Code 扩展面板选「从 VSIX 安装」{need}；{where}。'


def _vscode_registered(ext_root):
    """extensions.json 里是否登记了本扩展。能运行本扩展的 VS Code 都维护这个文件，
    所以文件不存在就是没登记；读不出内容时没法判断，当作已登记。"""
    path = ext_root / 'extensions.json'
    try:
        data = json.loads(path.read_bytes().decode('utf-8'))
    except FileNotFoundError:
        return False
    except (OSError, ValueError, UnicodeDecodeError):
        return True
    return not isinstance(data, list) or any(
        isinstance(e, dict) and (e.get('identifier') or {}).get('id') == VSCODE_ID for e in data)


def _vscode(home):
    source = _resource('vscode')
    if source is None:
        return _missing_resource('vscode')
    manifest = _read_json(source / 'package.json')
    if (not manifest or f"{manifest.get('publisher')}.{manifest.get('name')}" != VSCODE_ID
            or _version_key(manifest.get('version')) is None):
        return _row('vscode', 'unavailable', detail='服务自带的 VS Code 扩展清单无效')
    available = manifest['version']
    hint = _vsix_hint(available, (manifest.get('engines') or {}).get('vscode'))
    ext_root = home / '.vscode/extensions'
    if not _is_dir(_lstat(ext_root)) and not _is_dir(_lstat(VSCODE_APP)):
        return _row('vscode', 'unavailable', detail='未检测到 VS Code', available=available)
    found = []
    for entry in _listdir(ext_root):
        if not entry.name.startswith(VSCODE_ID + '-'):
            continue
        if not _is_dir(_lstat(entry)):
            return _row('vscode', 'conflict', detail=f'{entry.name} 不是普通目录（可能是链接），未改动', available=available)
        installed = _read_json(entry / 'package.json')
        if not installed or f"{installed.get('publisher')}.{installed.get('name')}" != VSCODE_ID:
            return _row('vscode', 'conflict', detail=f'{entry.name} 不是墨雀的 {VSCODE_ID}，未改动', available=available)
        found.append((entry, installed))
    if not found:
        return _row('vscode', 'missing', detail='尚未安装。' + hint, available=available)
    names = ', '.join(entry.name for entry, _ in found)
    if len(found) > 1:
        return _row('vscode', 'conflict', True, detail=f'存在多个版本目录（{names}），请在 VS Code 扩展面板卸载后重新安装',
                    available=available)
    entry, installed = found[0]
    version = installed.get('version') or entry.name[len(VSCODE_ID) + 1:]
    if _version_key(version) is None:
        return _row('vscode', 'conflict', True, detail=f'{entry.name} 的版本号无法识别，未改动', available=available)
    registered = _vscode_registered(ext_root)
    order = _compare(version, available)
    if order < 0:
        return _row('vscode', 'outdated', True, version, f'已安装 {version}，请更新到 {available}。' + hint, available)
    if order > 0:
        return _row('vscode', 'ready', True, version, f'已安装 {version}，比服务自带的 {available} 新，保留不降级', available)
    # VS Code 安装时会重写 package.json（加 __metadata），按内容比较；脚本按散列比较。
    modules = sorted(source.glob('*.js'))
    same = all(_is_file(_lstat(entry / p.name)) and _digest(entry / p.name) == _digest(p) for p in modules)
    # 发布许可和 VS Code 附加的安装信息不影响定位协议，不能据此要求重装。
    metadata = {'__metadata', 'license'}
    same = same and {k: v for k, v in installed.items() if k not in metadata} == {
        k: v for k, v in manifest.items() if k not in metadata}
    if not same:
        return _row('vscode', 'repair', True, version, f'已安装的 {version} 与服务自带的内容不同，请重新安装。' + hint, available)
    if not registered:
        return _row('vscode', 'repair', True, version, '扩展目录在，但 VS Code 没有登记，请在扩展面板重新安装。' + hint, available)
    return _row('vscode', 'ready', True, version, f'已安装 {version}', available)


# ---------------------------------------------------------------- Codex（交给 codex_setup）

def _codex_setup():
    try:
        from . import codex_setup
    except ImportError:
        return None
    return codex_setup


def _codex_row(data, fallback):
    """codex_setup 的行原样采用（含它自己的 action 文案），只补齐缺失字段并校验类型。"""
    row = _row('codex', 'unavailable', detail=fallback)
    if isinstance(data, dict):
        for key in KEYS:
            if key != 'id' and key in data:
                row[key] = data[key]
        row['installed'] = bool(row['installed'])
        row['version'] = str(row['version']) if row['version'] is not None else None
        row['availableVersion'] = str(row['availableVersion']) if row['availableVersion'] is not None else None
        row['detail'] = str(row['detail'] or '')
        if row['state'] not in STATES:
            row['state'] = 'unavailable'
        action = data.get('action')
        row['action'] = action if isinstance(action, str) and action else None
    return row


def _codex():
    module = _codex_setup()
    if module is None:
        return _row('codex', 'unavailable', detail='Codex 设置模块不可用')
    try:
        data = module.status()
    except module.SetupError as e:
        return _row('codex', 'unavailable', detail=str(e))
    except Exception as e:
        # 一个宿主读不出状态不能拖垮整张列表。
        return _row('codex', 'unavailable', detail=f'无法读取 Codex 设置状态：{_brief(e)}')
    return _codex_row(data, '无法识别 Codex 设置状态')


def _apply_codex():
    """安装、修复还是不动作由 codex_setup 自己判断；它拒绝时转成 IntegrationError。"""
    module = _codex_setup()
    if module is None:
        raise IntegrationError('Codex 设置模块不可用')
    try:
        result = module.apply()
    except module.SetupError as e:
        raise IntegrationError(str(e)) from e
    row = _codex_row(result, '无法识别 Codex 设置结果')
    return row, row['detail'] or '已完成'


# ---------------------------------------------------------------- 对外接口

def _verify(row, label, available, moved, backup):
    if row['state'] != 'ready':
        raise IntegrationError('安装后核对未通过：' + row['detail'])
    message = f'已安装 {label} {available}'
    if moved:
        message += f'，旧版备份在 {_tilde(backup)}'
    return row, message


def status():
    """六个宿主各一行，顺序固定。只核对磁盘，不推断宿主是否已加载。"""
    home = Path.home()
    return [_claude(home), _pi(home), _omp(home), _dsh(home), _codex(), _vscode(home)]


def apply(host):
    """对允许的宿主执行一次安装、更新或修复，返回最新一行加 message。拒绝时抛 IntegrationError。"""
    if host not in HOSTS:
        raise IntegrationError('不支持的宿主')
    home = Path.home()
    if host == 'claude':
        row, message = _apply_claude(home)
    elif host == 'pi':
        row, message = _apply_pi(home)
    elif host == 'omp':
        row, message = _apply_omp(home)
    elif host == 'dsh':
        row, message = _apply_dsh(home)
    elif host == 'codex':
        row, message = _apply_codex()
    else:
        row = _vscode(home)
        raise IntegrationError('VS Code 扩展由用户在 VS Code 中手动安装，墨雀不代为安装。' + row['detail'])
    return {**row, 'message': message}
