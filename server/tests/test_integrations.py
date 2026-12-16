"""integrations 的测试：全部在临时 HOME 下进行，不碰真实的 ~/.claude、~/.pi、~/.dsh、~/.vscode。

资源取仓库开发源 tools/（服务没有随附 integrations/ 时的回退路径）。DSH 另与真实的
node install.mjs 互相验证落点一致。只验证磁盘状态，不假设宿主已加载。
"""

import json
import os
import shutil
import stat
import subprocess
import tempfile
import types
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from app import integrations
from app.integrations import IntegrationError

TOOLS = integrations.SERVER_ROOT.parent / 'tools'
BACKUPS = '.local/share/inkfinch/backups'


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def row_for(host):
    return next(row for row in integrations.status() if row['id'] == host)


def write_json(path, data, indent=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=indent, ensure_ascii=False) + '\n', encoding='utf-8')


class TempHome(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix='inkfinch-integrations-', dir='/tmp'))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        env = patch.dict(os.environ, {'HOME': str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('DSH_HOME', None)
        # 不碰真实的 codex_setup（它会查询本机 launchd）；只有 CodexDelegationTests 换上自己的桩。
        stub = patch.object(integrations, '_codex_setup', return_value=None)
        stub.start()
        self.addCleanup(stub.stop)

    def assertMode(self, path, mode):
        self.assertEqual(stat.S_IMODE(path.lstat().st_mode), mode, str(path))

    def backups(self):
        root = self.home / BACKUPS
        return sorted(p.name for p in root.iterdir()) if root.is_dir() else []


class ContractTests(TempHome):
    def test_status_rows_follow_the_contract(self):
        rows = integrations.status()
        self.assertEqual([r['id'] for r in rows], list(integrations.HOSTS))
        for row in rows:
            self.assertEqual(set(row), set(integrations.KEYS))
            self.assertIn(row['state'], integrations.STATES)
            self.assertIsInstance(row['installed'], bool)
            self.assertIsInstance(row['name'], str)
            self.assertIsInstance(row['detail'], str)
            for key in ('version', 'availableVersion'):
                self.assertTrue(row[key] is None or isinstance(row[key], str), key)
            self.assertTrue(row['action'] is None or isinstance(row['action'], str))

    def test_apply_rejects_unknown_host(self):
        with self.assertRaises(IntegrationError):
            integrations.apply('../etc')

    def test_resource_prefers_packaged_dir_and_falls_back_to_repo(self):
        self.assertEqual(integrations._resource('claude'), TOOLS / 'claude')
        root = Path(tempfile.mkdtemp(prefix='inkfinch-root-', dir='/tmp'))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        marker = root / 'integrations/claude/.claude-plugin/plugin.json'
        marker.parent.mkdir(parents=True)
        marker.write_text('{}')
        with patch.object(integrations, 'SERVER_ROOT', root):
            self.assertEqual(integrations._resource('claude'), root / 'integrations/claude')
            self.assertIsNone(integrations._resource('pi'))
            rows = {r['id']: r for r in integrations.status()}
            self.assertEqual(rows['pi']['state'], 'unavailable')
            self.assertIsNone(rows['pi']['action'])
            with self.assertRaises(IntegrationError):
                integrations.apply('pi')


class ClaudeModTests(TempHome):
    ROOT = Path('.claude/skills/inkfinch')

    def row(self):
        return integrations.status()[0]

    def install(self):
        return integrations.apply('claude')

    def test_install_then_idempotent(self):
        row = self.row()
        self.assertEqual((row['state'], row['installed'], row['action']), ('missing', False, '安装'))
        self.assertIsNone(row['version'])
        result = self.install()
        self.assertEqual(result['state'], 'ready')
        self.assertEqual(result['version'], result['availableVersion'])
        self.assertIn('已安装 Claude Code Mod', result['message'])
        root = self.home / self.ROOT
        for rel in integrations.CLAUDE_FILES:
            self.assertEqual(digest(root / rel), digest(TOOLS / 'claude' / rel))
            self.assertMode(root / rel, 0o600)
        self.assertMode(root, 0o700)
        self.assertMode(root / 'hooks', 0o700)
        self.assertEqual(self.backups(), [])
        before = root.lstat().st_ino
        again = self.install()
        self.assertEqual(again['message'], '已是最新，无需更改')
        self.assertEqual(self.row()['state'], 'ready')
        self.assertIsNone(self.row()['action'])
        self.assertEqual(root.lstat().st_ino, before)
        self.assertEqual(self.backups(), [])

    def test_modified_copy_is_a_conflict_and_is_left_alone(self):
        self.install()
        target = self.home / self.ROOT / 'hooks/register.ts'
        target.write_text(target.read_text() + '\n// 用户改过\n')
        row = self.row()
        self.assertEqual((row['state'], row['installed'], row['action']), ('conflict', True, None))
        self.assertIn('手动修改', row['detail'])
        with self.assertRaises(IntegrationError) as caught:
            self.install()
        self.assertEqual(str(caught.exception), row['detail'])
        self.assertTrue(target.read_text().endswith('// 用户改过\n'))
        self.assertEqual(self.backups(), [])

    def test_symlink_at_install_path_is_refused(self):
        elsewhere = self.home / 'elsewhere/mod'
        shutil.copytree(TOOLS / 'claude', elsewhere)
        link = self.home / self.ROOT
        link.parent.mkdir(parents=True)
        link.symlink_to(elsewhere, target_is_directory=True)
        row = self.row()
        self.assertEqual((row['state'], row['installed']), ('conflict', False))
        with self.assertRaises(IntegrationError):
            self.install()
        self.assertTrue(link.is_symlink())
        self.assertEqual(digest(elsewhere / 'hooks/register.ts'), digest(TOOLS / 'claude/hooks/register.ts'))
        self.assertEqual(self.backups(), [])

    def test_unrecognized_directory_is_a_conflict(self):
        (self.home / self.ROOT / 'SKILL.md').parent.mkdir(parents=True)
        (self.home / self.ROOT / 'SKILL.md').write_text('别人的东西')
        row = self.row()
        self.assertEqual((row['state'], row['installed'], row['action']), ('conflict', False, None))
        with self.assertRaises(IntegrationError):
            self.install()
        self.assertTrue((self.home / self.ROOT / 'SKILL.md').exists())

    def test_missing_file_is_repaired_with_backup(self):
        self.install()
        (self.home / self.ROOT / 'hooks/hooks.json').unlink()
        row = self.row()
        self.assertEqual((row['state'], row['action']), ('repair', '修复'))
        self.assertIn('hooks/hooks.json', row['detail'])
        result = self.install()
        self.assertEqual(result['state'], 'ready')
        self.assertIn('备份在', result['message'])
        backups = self.backups()
        self.assertEqual(len(backups), 1)
        old = self.home / BACKUPS / backups[0] / 'inkfinch'
        self.assertFalse((old / 'hooks/hooks.json').exists())
        self.assertEqual(digest(old / 'hooks/register.ts'), digest(TOOLS / 'claude/hooks/register.ts'))
        self.assertEqual(self.row()['state'], 'ready')

    def test_outdated_is_updated_with_backup(self):
        self.install()
        manifest = self.home / self.ROOT / '.claude-plugin/plugin.json'
        data = json.loads(manifest.read_text())
        data['version'] = '0.0.9'
        write_json(manifest, data)
        row = self.row()
        self.assertEqual((row['state'], row['version'], row['action']), ('outdated', '0.0.9', '更新'))
        result = self.install()
        self.assertEqual(result['state'], 'ready')
        old = self.home / BACKUPS / self.backups()[0] / 'inkfinch/.claude-plugin/plugin.json'
        self.assertEqual(json.loads(old.read_text())['version'], '0.0.9')
        self.assertEqual(json.loads(manifest.read_text())['version'], result['availableVersion'])

    def test_newer_copy_is_kept_and_not_downgraded(self):
        self.install()
        manifest = self.home / self.ROOT / '.claude-plugin/plugin.json'
        data = json.loads(manifest.read_text())
        data['version'] = '9.9.9'
        write_json(manifest, data)
        row = self.row()
        self.assertEqual((row['state'], row['version'], row['action']), ('ready', '9.9.9', None))
        self.assertIn('不降级', row['detail'])
        self.assertEqual(self.install()['message'], '已是最新，无需更改')
        self.assertEqual(json.loads(manifest.read_text())['version'], '9.9.9')
        self.assertEqual(self.backups(), [])

    def test_write_failure_puts_the_old_copy_back(self):
        self.install()
        manifest = self.home / self.ROOT / '.claude-plugin/plugin.json'
        data = json.loads(manifest.read_text())
        data['version'] = '0.0.9'
        write_json(manifest, data)
        with patch.object(integrations.os, 'replace', side_effect=OSError('disk full')):
            with self.assertRaises(IntegrationError) as caught:
                self.install()
        self.assertIn('安装失败：disk full', str(caught.exception))
        self.assertEqual(json.loads(manifest.read_text())['version'], '0.0.9')
        self.assertEqual(self.row()['state'], 'outdated')
        self.assertEqual(sorted(p.name for p in (self.home / '.claude/skills').iterdir()), ['inkfinch'])
        self.assertEqual(self.install()['state'], 'ready')

    def test_write_failure_reports_where_the_old_copy_went_when_it_cannot_return(self):
        self.install()
        manifest = self.home / self.ROOT / '.claude-plugin/plugin.json'
        data = json.loads(manifest.read_text())
        data['version'] = '0.0.9'
        write_json(manifest, data)
        real_move, moves = shutil.move, []

        def move_then_fail(src, dst):
            moves.append(src)
            if len(moves) > 1:
                raise OSError('restore blocked')
            return real_move(src, dst)

        with patch.object(integrations.os, 'replace', side_effect=OSError('disk full')), \
                patch.object(integrations.shutil, 'move', side_effect=move_then_fail):
            with self.assertRaises(IntegrationError) as caught:
                self.install()
        self.assertIn('安装失败：disk full；旧版已移到 ~/.local/share/inkfinch/backups/claude-', str(caught.exception))
        self.assertNotIn(str(self.home), str(caught.exception))
        self.assertFalse((self.home / self.ROOT).exists())
        self.assertEqual(self.row()['state'], 'missing')
        backups = self.backups()
        self.assertEqual(len(backups), 1)
        self.assertTrue((self.home / BACKUPS / backups[0] / 'inkfinch/.claude-plugin/plugin.json').exists())

    def test_unavailable_without_packaged_resources(self):
        empty = Path(tempfile.mkdtemp(prefix='inkfinch-empty-', dir='/tmp'))
        self.addCleanup(shutil.rmtree, empty, ignore_errors=True)
        with patch.object(integrations, 'SERVER_ROOT', empty):
            row = self.row()
            self.assertEqual((row['state'], row['action']), ('unavailable', None))
            with self.assertRaises(IntegrationError):
                self.install()
        self.assertFalse((self.home / self.ROOT).exists())


class PiExtensionTests(TempHome):
    TARGET = Path('.pi/agent/extensions/inkfinch.ts')

    def row(self):
        return integrations.status()[1]

    def test_install_then_idempotent(self):
        self.assertEqual((self.row()['state'], self.row()['action']), ('missing', '安装'))
        result = integrations.apply('pi')
        self.assertEqual(result['state'], 'ready')
        self.assertEqual(result['version'], integrations.VERSION)
        target = self.home / self.TARGET
        self.assertEqual(digest(target), digest(TOOLS / 'pi/inkfinch.ts'))
        self.assertMode(target, 0o600)
        self.assertMode(target.parent, 0o700)
        self.assertEqual(self.backups(), [])
        self.assertEqual(integrations.apply('pi')['message'], '已是最新，无需更改')
        self.assertEqual(self.backups(), [])

    def test_known_old_release_is_outdated_and_updated(self):
        target = self.home / self.TARGET
        target.parent.mkdir(parents=True)
        target.write_text('// 旧版 0.5.1 的内容\n')
        with patch.object(integrations, 'PI_KNOWN_OLD', {digest(target): '0.5.1'}):
            row = self.row()
            self.assertEqual((row['state'], row['version'], row['availableVersion'], row['action']),
                             ('outdated', '0.5.1', integrations.VERSION, '更新'))
            result = integrations.apply('pi')
        self.assertEqual(result['state'], 'ready')
        old = self.home / BACKUPS / self.backups()[0] / 'inkfinch.ts'
        self.assertEqual(old.read_text(), '// 旧版 0.5.1 的内容\n')

    def test_unknown_content_is_a_conflict(self):
        target = self.home / self.TARGET
        target.parent.mkdir(parents=True)
        target.write_text('// 不知道哪来的\n')
        row = self.row()
        self.assertEqual((row['state'], row['installed'], row['action']), ('conflict', True, None))
        with self.assertRaises(IntegrationError):
            integrations.apply('pi')
        self.assertEqual(target.read_text(), '// 不知道哪来的\n')
        self.assertEqual(self.backups(), [])

    def test_symlink_is_refused(self):
        real = self.home / 'elsewhere/inkfinch.ts'
        real.parent.mkdir()
        shutil.copyfile(TOOLS / 'pi/inkfinch.ts', real)
        target = self.home / self.TARGET
        target.parent.mkdir(parents=True)
        target.symlink_to(real)
        row = self.row()
        self.assertEqual((row['state'], row['installed']), ('conflict', False))
        with self.assertRaises(IntegrationError):
            integrations.apply('pi')
        self.assertTrue(target.is_symlink())
        self.assertEqual(digest(real), digest(TOOLS / 'pi/inkfinch.ts'))


PROFILE = {'name': 'dsh-profile-desktop', 'private': True, 'dependencies': {'other': '1.0.0'},
           'dsh': {'profile': {'bundles': ['base', 'other']}}}


class OmpExtensionTests(TempHome):
    TARGET = Path('.omp/agent/extensions/inkfinch.ts')

    def row(self):
        return row_for('omp')

    def test_install_then_idempotent_without_touching_pi(self):
        pi_target = self.home / '.pi/agent/extensions/inkfinch.ts'
        pi_target.parent.mkdir(parents=True)
        pi_target.write_text('// 用户自己的 pi 扩展\n')
        row = self.row()
        self.assertEqual((row['state'], row['installed'], row['action']), ('missing', False, '安装'))
        self.assertIn('OMP', row['name'])
        result = integrations.apply('omp')
        self.assertEqual(result['state'], 'ready')
        self.assertEqual(result['version'], integrations.VERSION)
        self.assertIn('已安装 OMP 扩展', result['message'])
        target = self.home / self.TARGET
        self.assertEqual(digest(target), digest(TOOLS / 'omp/inkfinch.ts'))
        self.assertMode(target, 0o600)
        self.assertMode(target.parent, 0o700)
        self.assertEqual(self.backups(), [])
        self.assertEqual(integrations.apply('omp')['message'], '已是最新，无需更改')
        self.assertEqual(pi_target.read_text(), '// 用户自己的 pi 扩展\n')
        self.assertEqual(self.backups(), [])

    def test_known_0_9_2_release_is_outdated_and_updated_with_backup(self):
        target = self.home / self.TARGET
        target.parent.mkdir(parents=True)
        target.write_text('// 0.9.2 的已发布内容\n')
        target.chmod(0o600)
        published = digest(target)
        with patch.object(integrations, 'OMP_KNOWN_OLD', {published: '0.9.2'}):
            row = self.row()
            self.assertEqual((row['state'], row['version'], row['availableVersion'], row['action']),
                             ('outdated', '0.9.2', integrations.VERSION, '更新'))
            result = integrations.apply('omp')
        self.assertEqual(result['state'], 'ready')
        old = self.home / BACKUPS / self.backups()[0] / 'inkfinch.ts'
        self.assertEqual(old.read_text(), '// 0.9.2 的已发布内容\n')
        self.assertMode(old, 0o600)

    def test_modified_omp_extension_is_a_conflict_and_is_left_alone(self):
        integrations.apply('omp')
        target = self.home / self.TARGET
        target.write_text(target.read_text() + '\n// 用户改过\n')
        row = self.row()
        self.assertEqual((row['state'], row['installed'], row['action']), ('conflict', True, None))
        self.assertIn('手动修改', row['detail'])
        with self.assertRaises(IntegrationError):
            integrations.apply('omp')
        self.assertTrue(target.read_text().endswith('// 用户改过\n'))
        self.assertEqual(self.backups(), [])


class DshPluginTests(TempHome):
    DESKTOP = Path('.dsh/profiles/desktop')
    TARGET = Path('.local/share/inkfinch/plugins/dsh-inkfinch')

    def setUp(self):
        super().setUp()
        write_json(self.home / self.DESKTOP / 'package.json', PROFILE)

    def row(self):
        return row_for('dsh')

    def install(self):
        return integrations.apply('dsh')

    def profile(self):
        return json.loads((self.home / self.DESKTOP / 'package.json').read_text())

    def test_install_then_idempotent(self):
        row = self.row()
        self.assertEqual((row['state'], row['installed'], row['action']), ('missing', False, '安装'))
        result = self.install()
        self.assertEqual(result['state'], 'ready')
        self.assertIn('已安装 dsh-inkfinch', result['message'])
        target = self.home / self.TARGET
        manifest = json.loads((target / 'package.json').read_text())
        self.assertEqual(manifest['name'], 'dsh-inkfinch')
        for rel in manifest['files']:
            self.assertEqual(digest(target / rel), digest(TOOLS / 'dsh' / rel))
        link = self.home / self.DESKTOP / 'node_modules/dsh-inkfinch'
        self.assertEqual(os.readlink(link), str(target))
        profile = self.profile()
        self.assertEqual(profile['dependencies'], {'other': '1.0.0', 'dsh-inkfinch': f'link:{target}'})
        self.assertEqual(profile['dsh']['profile']['bundles'], ['base', 'other', 'dsh-inkfinch'])
        backups = self.backups()
        self.assertEqual(len(backups), 1)
        self.assertTrue(backups[0].startswith('dsh-'))
        self.assertEqual(json.loads((self.home / BACKUPS / backups[0] / 'package.json').read_text()), PROFILE)
        self.assertEqual(self.install()['message'], '已是最新，无需更改')
        self.assertEqual(self.backups(), backups)
        self.assertEqual(self.row()['state'], 'ready')

    def test_failed_profile_write_leaves_no_unregistered_installation(self):
        with patch.object(integrations.os, 'replace', side_effect=OSError('disk full')):
            with self.assertRaises(IntegrationError):
                self.install()
        self.assertEqual(self.profile(), PROFILE)
        self.assertFalse((self.home / self.TARGET).exists())
        self.assertFalse((self.home / self.DESKTOP / 'node_modules/dsh-inkfinch').is_symlink())
        self.assertEqual(self.install()['state'], 'ready')

    def test_requires_desktop_profile(self):
        (self.home / self.DESKTOP / 'package.json').unlink()
        row = self.row()
        self.assertEqual((row['state'], row['action']), ('unavailable', None))
        self.assertIn('启动一次', row['detail'])
        with self.assertRaises(IntegrationError):
            self.install()
        self.assertFalse((self.home / self.TARGET).exists())

    def test_unrecognized_profile_is_unavailable(self):
        write_json(self.home / self.DESKTOP / 'package.json', {'name': 'someone-else'})
        self.assertEqual(self.row()['state'], 'unavailable')
        with self.assertRaises(IntegrationError):
            self.install()

    def test_foreign_source_in_profile_is_not_overwritten(self):
        profile = json.loads(json.dumps(PROFILE))
        profile['dependencies']['dsh-inkfinch'] = 'another-source'
        write_json(self.home / self.DESKTOP / 'package.json', profile)
        row = self.row()
        self.assertEqual((row['state'], row['action']), ('conflict', None))
        self.assertIn('another-source', row['detail'])
        with self.assertRaises(IntegrationError):
            self.install()
        self.assertEqual(self.profile(), profile)
        self.assertFalse((self.home / self.TARGET).exists())

    def test_foreign_link_is_not_overwritten(self):
        elsewhere = self.home / 'elsewhere/dsh-inkfinch'
        elsewhere.mkdir(parents=True)
        link = self.home / self.DESKTOP / 'node_modules/dsh-inkfinch'
        link.parent.mkdir()
        link.symlink_to(elsewhere, target_is_directory=True)
        row = self.row()
        self.assertEqual(row['state'], 'conflict')
        with self.assertRaises(IntegrationError):
            self.install()
        self.assertEqual(os.readlink(link), str(elsewhere))
        self.assertFalse((self.home / self.TARGET).exists())

    def test_unregistered_target_is_not_overwritten(self):
        shutil.copytree(TOOLS / 'dsh', self.home / self.TARGET, ignore=shutil.ignore_patterns('test', 'README.md', 'install.mjs'))
        row = self.row()
        self.assertEqual(row['state'], 'conflict')
        with self.assertRaises(IntegrationError):
            self.install()
        self.assertEqual(self.profile(), PROFILE)

    def test_outdated_0_1_0_is_updated_with_backup(self):
        target = self.home / self.TARGET
        write_json(target / 'package.json', {'name': 'dsh-inkfinch', 'version': '0.1.0', 'files': ['index.js']})
        (target / 'index.js').write_text('// 0.1.0 只含通知定位\n')
        profile = json.loads(json.dumps(PROFILE))
        profile['dependencies']['dsh-inkfinch'] = f'link:{target}'
        profile['dsh']['profile']['bundles'].append('dsh-inkfinch')
        write_json(self.home / self.DESKTOP / 'package.json', profile)
        row = self.row()
        available = json.loads((TOOLS / 'dsh/package.json').read_text())['version']
        self.assertEqual((row['state'], row['version'], row['availableVersion'], row['action']),
                         ('outdated', '0.1.0', available, '更新'))
        result = self.install()
        self.assertEqual(result['state'], 'ready')
        old = self.home / BACKUPS / self.backups()[0] / 'dsh-inkfinch'
        self.assertEqual((old / 'index.js').read_text(), '// 0.1.0 只含通知定位\n')
        self.assertEqual(json.loads((target / 'package.json').read_text())['version'], available)
        link = self.home / self.DESKTOP / 'node_modules/dsh-inkfinch'
        self.assertEqual(os.readlink(link), str(target))

    def test_broken_link_and_registration_are_repaired(self):
        self.install()
        (self.home / self.DESKTOP / 'node_modules/dsh-inkfinch').unlink()
        profile = self.profile()
        profile['dsh']['profile']['bundles'].remove('dsh-inkfinch')
        write_json(self.home / self.DESKTOP / 'package.json', profile, indent=2)
        row = self.row()
        self.assertEqual((row['state'], row['action']), ('repair', '修复'))
        result = self.install()
        self.assertEqual(result['state'], 'ready')
        self.assertEqual(self.profile()['dsh']['profile']['bundles'][-1], 'dsh-inkfinch')
        self.assertEqual(os.readlink(self.home / self.DESKTOP / 'node_modules/dsh-inkfinch'), str(self.home / self.TARGET))

    def test_modified_file_is_a_conflict(self):
        self.install()
        (self.home / self.TARGET / 'index.js').write_text('// 改过\n')
        row = self.row()
        self.assertEqual((row['state'], row['action']), ('conflict', None))
        with self.assertRaises(IntegrationError):
            self.install()
        self.assertEqual((self.home / self.TARGET / 'index.js').read_text(), '// 改过\n')

    def test_newer_complete_copy_is_kept(self):
        self.install()
        manifest = self.home / self.TARGET / 'package.json'
        data = json.loads(manifest.read_text())
        data['version'] = '9.0.0'
        write_json(manifest, data)
        row = self.row()
        self.assertEqual((row['state'], row['version'], row['action']), ('ready', '9.0.0', None))
        self.assertEqual(self.install()['message'], '已是最新，无需更改')
        self.assertEqual(json.loads(manifest.read_text())['version'], '9.0.0')

    def test_dsh_home_env_is_honoured_like_the_installer(self):
        alt = self.home / 'alt-dsh'
        write_json(alt / 'profiles/desktop/package.json', PROFILE)
        os.environ['DSH_HOME'] = str(alt)
        self.assertEqual(self.row()['state'], 'missing')
        self.assertEqual(self.install()['state'], 'ready')
        self.assertEqual(os.readlink(alt / 'profiles/desktop/node_modules/dsh-inkfinch'), str(self.home / self.TARGET))
        self.assertFalse((self.home / self.DESKTOP / 'node_modules').exists())

    def test_agrees_with_the_node_installer(self):
        node = shutil.which('node')
        installer = TOOLS / 'dsh/install.mjs'
        if not node or not installer.is_file():
            self.skipTest('需要 node 和 tools/dsh/install.mjs')
        env = {'HOME': str(self.home), 'DSH_HOME': str(self.home / '.dsh'), 'PATH': os.environ.get('PATH', '')}
        run = lambda: subprocess.run([node, str(installer)], env=env, capture_output=True, text=True, timeout=60)
        # 墨雀装的，node 安装器认得出并且不冲突。
        self.assertEqual(self.install()['state'], 'ready')
        done = run()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.row()['state'], 'ready')
        shutil.rmtree(self.home / self.TARGET)
        (self.home / self.DESKTOP / 'node_modules/dsh-inkfinch').unlink()
        shutil.rmtree(self.home / BACKUPS)
        # node 装的，墨雀认得出是同一份。
        done = run()
        self.assertEqual(done.returncode, 0, done.stderr)
        row = self.row()
        self.assertEqual((row['state'], row['version']), ('ready', row['availableVersion']))
        self.assertEqual(self.install()['message'], '已是最新，无需更改')


class VsCodeExtensionTests(TempHome):
    EXT = Path('.vscode/extensions')

    def setUp(self):
        super().setUp()
        app = patch.object(integrations, 'VSCODE_APP', self.home / 'no-such.app')
        app.start()
        self.addCleanup(app.stop)

    def row(self):
        return row_for('vscode')

    def available(self):
        return json.loads((TOOLS / 'vscode/package.json').read_text())['version']

    def install_like_vscode(self, version=None, registered=True, tweak=None):
        """模仿 VS Code 从 VSIX 解包：package.json 被重写并加上 __metadata。"""
        version = version or self.available()
        folder = self.home / self.EXT / f'inkfinch.terminal-focus-{version}'
        folder.mkdir(parents=True)
        for js in TOOLS.glob('vscode/*.js'):
            shutil.copyfile(js, folder / js.name)
        manifest = json.loads((TOOLS / 'vscode/package.json').read_text())
        manifest['version'] = version
        if tweak:
            tweak(manifest)
        write_json(folder / 'package.json', {**manifest, '__metadata': {'installedTimestamp': 1}}, indent=4)
        if registered:
            write_json(self.home / self.EXT / 'extensions.json', [
                {'identifier': {'id': 'inkfinch.terminal-focus'}, 'version': version,
                 'relativeLocation': folder.name}])
        return folder

    def test_unavailable_without_vscode(self):
        row = self.row()
        self.assertEqual((row['state'], row['installed'], row['action']), ('unavailable', False, None))
        with self.assertRaises(IntegrationError):
            integrations.apply('vscode')

    def test_missing_gives_concrete_guidance_but_never_installs(self):
        (self.home / self.EXT).mkdir(parents=True)
        row = self.row()
        self.assertEqual((row['state'], row['action']), ('missing', None))
        self.assertIn(f'inkfinch.terminal-focus-{self.available()}.vsix', row['detail'])
        self.assertIn('从 VSIX 安装', row['detail'])
        with self.assertRaises(IntegrationError) as caught:
            integrations.apply('vscode')
        self.assertIn('不代为安装', str(caught.exception))
        self.assertEqual(list((self.home / self.EXT).iterdir()), [])

    def test_ready_when_installed_copy_matches(self):
        self.install_like_vscode()
        row = self.row()
        self.assertEqual((row['state'], row['installed'], row['version'], row['action']), ('ready', True, self.available(), None))
        self.assertFalse(row['detail'].startswith('尚未安装'))

    def test_guidance_names_the_vsix_without_local_paths_or_cli(self):
        (self.home / self.EXT).mkdir(parents=True)
        self.install_like_vscode(version='0.0.0')
        detail = self.row()['detail']
        name = f'inkfinch.terminal-focus-{self.available()}.vsix'
        vsix = integrations.SERVER_ROOT.parent / 'build' / name
        self.assertIn(f'仓库 build/ 下已有 {name}' if vsix.is_file() else 'build-vscode-extension.py', detail)
        self.assertIn('Finder', detail)
        self.assertIn('从 VSIX 安装', detail)
        self.assertNotIn('code --install-extension', detail)
        self.assertNotIn(str(integrations.SERVER_ROOT.parent), detail)

    def test_action_is_always_null_because_nothing_is_executed(self):
        (self.home / self.EXT).mkdir(parents=True)
        self.assertEqual(self.row()['state'], 'missing')
        self.assertIsNone(self.row()['action'])
        old = self.install_like_vscode(version='0.0.0')
        self.assertEqual(self.row()['state'], 'outdated')
        self.assertIsNone(self.row()['action'])
        shutil.rmtree(old)
        folder = self.install_like_vscode()
        self.assertEqual(self.row()['state'], 'ready')
        self.assertIsNone(self.row()['action'])
        (folder / 'terminal-focus.js').write_text('// 改过\n')
        self.assertEqual(self.row()['state'], 'repair')
        self.assertIsNone(self.row()['action'])
        self.install_like_vscode(version='0.0.0')
        self.assertEqual(self.row()['state'], 'conflict')
        self.assertIsNone(self.row()['action'])

    def test_license_change_is_not_a_broken_terminal_integration(self):
        folder = self.install_like_vscode()
        manifest = json.loads((folder / 'package.json').read_text())
        write_json(folder / 'package.json', {**manifest, 'license': 'Apache-2.0'})
        self.assertEqual(self.row()['state'], 'ready')

    def test_same_version_with_different_content_needs_reinstall(self):
        folder = self.install_like_vscode()
        (folder / 'terminal-focus.js').write_text('// 改过\n')
        row = self.row()
        self.assertEqual((row['state'], row['action']), ('repair', None))
        self.assertIn('重新安装', row['detail'])
        self.assertEqual((folder / 'terminal-focus.js').read_text(), '// 改过\n')

    def test_unregistered_folder_needs_reinstall(self):
        self.install_like_vscode(registered=False)
        self.assertEqual(self.row()['state'], 'repair')
        write_json(self.home / self.EXT / 'extensions.json', [{'identifier': {'id': 'other.ext'}}])
        self.assertEqual(self.row()['state'], 'repair')

    def test_outdated_and_multiple_versions(self):
        self.install_like_vscode(version='0.0.0')
        row = self.row()
        self.assertEqual((row['state'], row['version'], row['action']), ('outdated', '0.0.0', None))
        self.assertIn(self.available(), row['detail'])
        self.install_like_vscode()
        row = self.row()
        self.assertEqual((row['state'], row['action']), ('conflict', None))
        self.assertIn('卸载', row['detail'])

    def test_symlinked_extension_folder_is_refused(self):
        real = self.home / 'real'
        shutil.copytree(TOOLS / 'vscode', real, ignore=shutil.ignore_patterns('test', 'README.md'))
        (self.home / self.EXT).mkdir(parents=True)
        (self.home / self.EXT / f'inkfinch.terminal-focus-{self.available()}').symlink_to(real, target_is_directory=True)
        row = self.row()
        self.assertEqual((row['state'], row['installed']), ('conflict', False))


class PrivacyTests(TempHome):
    def test_rows_and_messages_never_contain_absolute_home_or_repo_paths(self):
        foreign = json.loads(json.dumps(PROFILE))
        foreign['dependencies']['dsh-inkfinch'] = f'link:{self.home}/somewhere/dsh-inkfinch'
        write_json(self.home / DshPluginTests.DESKTOP / 'package.json', foreign)
        (self.home / VsCodeExtensionTests.EXT).mkdir(parents=True)
        rows = {r['id']: r for r in integrations.status()}
        texts = [r['detail'] for r in rows.values()]
        self.assertIn(f'link:~/somewhere/dsh-inkfinch', rows['dsh']['detail'])
        write_json(self.home / DshPluginTests.DESKTOP / 'package.json', PROFILE)
        for host in ('claude', 'pi', 'omp', 'dsh'):
            texts.append(integrations.apply(host)['message'])
        manifest = self.home / ClaudeModTests.ROOT / '.claude-plugin/plugin.json'
        data = json.loads(manifest.read_text())
        data['version'] = '0.0.1'
        write_json(manifest, data)
        texts.append(integrations.apply('claude')['message'])
        self.assertIn('旧版备份在 ~/.local/share/inkfinch/backups/claude-', texts[-1])
        for text in texts:
            self.assertNotIn(str(self.home), text)
            self.assertNotIn(str(integrations.SERVER_ROOT.parent), text)


class FakeSetup:
    SetupError = type('SetupError', (Exception,), {})


class CodexDelegationTests(TempHome):
    def setUp(self):
        super().setUp()
        self.module = types.ModuleType('app.codex_setup')
        self.module.SetupError = FakeSetup.SetupError
        self.module.status = lambda: {'id': 'codex', 'name': 'Codex 桌面版', 'installed': True, 'version': '0.1.0',
                                      'availableVersion': None, 'state': 'repair', 'detail': '登录项缺失', 'action': '配置'}
        self.module.apply = lambda: {'id': 'codex', 'name': 'Codex 桌面版', 'installed': True, 'version': '0.1.0',
                                     'availableVersion': None, 'state': 'ready', 'detail': '已配置', 'action': None}
        stub = patch.object(integrations, '_codex_setup', return_value=self.module)
        stub.start()
        self.addCleanup(stub.stop)

    def row(self):
        return row_for('codex')

    def test_a_crash_in_codex_setup_does_not_take_down_the_list(self):
        def broken():
            raise AttributeError("'NoneType' object has no attribute 'get'")
        self.module.status = broken
        rows = {row['id']: row for row in integrations.status()}
        self.assertEqual(len(rows), len(integrations.HOSTS))
        self.assertEqual((rows['codex']['state'], rows['codex']['action']), ('unavailable', None))
        self.assertIn('无法读取 Codex 设置状态', rows['codex']['detail'])
        self.assertEqual(rows['claude']['state'], 'missing')

    def test_status_and_apply_are_delegated(self):
        row = self.row()
        self.assertEqual((row['id'], row['state'], row['action'], row['detail']), ('codex', 'repair', '配置', '登录项缺失'))
        result = integrations.apply('codex')
        self.assertEqual((result['state'], result['message']), ('ready', '已配置'))

    def test_outdated_without_action_stays_without_action(self):
        self.module.status = lambda: {'id': 'codex', 'state': 'outdated', 'detail': '守护进程旧', 'action': None,
                                      'installed': True, 'version': '1', 'availableVersion': None, 'name': 'Codex 桌面版'}
        self.assertIsNone(self.row()['action'])

    def test_setup_error_becomes_integration_error(self):
        def refuse():
            raise self.module.SetupError('已有其他来源的登录项，未覆盖')
        self.module.apply = refuse
        with self.assertRaises(IntegrationError) as caught:
            integrations.apply('codex')
        self.assertEqual(str(caught.exception), '已有其他来源的登录项，未覆盖')
        self.assertNotIsInstance(caught.exception, self.module.SetupError)

    def test_incomplete_row_is_filled_with_defaults(self):
        self.module.status = lambda: {'id': 'codex', 'state': 'weird', 'version': 3}
        row = self.row()
        self.assertEqual(row['state'], 'unavailable')
        self.assertEqual(row['version'], '3')
        self.assertIsNone(row['action'])
        self.assertEqual(row['name'], 'Codex 桌面版')

    def test_missing_module_is_unavailable(self):
        with patch.object(integrations, '_codex_setup', return_value=None):
            self.assertEqual(self.row()['state'], 'unavailable')
            with self.assertRaises(IntegrationError):
                integrations.apply('codex')


if __name__ == '__main__':
    unittest.main()
