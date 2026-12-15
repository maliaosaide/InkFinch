"""真实仓库打包到隔离目录；用假 launchd、假依赖安装覆盖保护和恢复，不改当前后台。"""

import importlib.util
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import config, mac_control, release, service

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('install_runtime', ROOT / 'scripts/install_runtime.py')
installer = importlib.util.module_from_spec(SPEC)
with patch.object(sys, 'path', sys.path.copy()):
    SPEC.loader.exec_module(installer)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.runtime = self.home / 'runtime'
        self.res = self.home / 'InkFinch.app/Contents/Resources'
        self.bundle = self.res / 'server'
        self.res.mkdir(parents=True)
        shutil.copyfile(ROOT / 'macos/Info.plist', self.res.parent / 'Info.plist')
        self.expected = release.build_payload(ROOT, self.bundle)
        self.enterContext(patch.object(service, 'PLIST', self.home / 'test.plist'))
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.enterContext(patch.object(service, 'launchd_status', return_value={'loaded': False}))
        self.stop = self.enterContext(patch.object(installer, '_stop'))
        self.start = self.enterContext(patch.object(installer, '_start'))
        self.real_deps = installer._dependencies
        self.deps = self.enterContext(patch.object(installer, '_dependencies'))

    def legacy(self, version):
        (self.runtime / 'app').mkdir(parents=True)
        (self.runtime / 'app/config.py').write_text(f'VERSION = "{version}"\n')
        (self.runtime / 'app/old.py').write_text('# 旧模块')
        (self.runtime / 'models').mkdir()
        (self.runtime / 'models/existing').write_text('preserve')

    def test_fresh_install_and_native_menu_resolve_the_same_actual_app_folder(self):
        with patch.object(mac_control, '__file__', str(self.bundle / 'app/mac_control.py')):
            self.assertEqual(mac_control._update_status()['state'], 'upgrade')
        self.assertEqual(installer.install(self.res, self.runtime), 0)
        self.assertEqual(release.identity(self.runtime), self.expected)
        self.assertEqual(release.status(self.runtime, self.bundle)['state'], 'current')
        self.assertEqual(self.expected['version'], config.VERSION)
        self.assertEqual(len(list((self.runtime / 'integrations/vscode').glob('*.vsix'))), 1)
        self.assertFalse((self.runtime / '__main__.py').exists())
        self.start.assert_called_once()
        self.stop.assert_not_called()

    def test_source_and_bundle_same_digest_even_across_builds(self):
        with patch.object(installer, '_dependencies'), patch.object(installer, '_start'):
            installer.install(ROOT, self.runtime)
        self.assertEqual(release.identity(self.runtime), self.expected)
        (self.runtime / 'integrations/.DS_Store').write_bytes(b'not part of a release')
        self.assertEqual(release.status(self.runtime, self.bundle)['state'], 'current')
        (self.runtime / 'app/main.py').write_text('# local patch')
        self.assertEqual(installer.install(self.res, self.runtime), release.EXIT_BLOCKED)
        self.assertEqual((self.runtime / 'app/main.py').read_text(), '# local patch')
        self.start.assert_not_called()

    def test_older_and_same_version_conflict_do_not_touch_legacy_runtime(self):
        for version in ('10.0.0', config.VERSION):
            with self.subTest(version=version):
                self.runtime = self.home / version
                self.legacy(version)
                before = release.identity(self.runtime)
                self.assertEqual(installer.install(self.res, self.runtime), release.EXIT_BLOCKED)
                self.assertEqual(release.identity(self.runtime), before)
        self.deps.assert_not_called()
        self.start.assert_not_called()
        self.stop.assert_not_called()

    def test_legacy_app_without_manifest_cannot_overwrite_same_version_fix(self):
        self.legacy('0.7.0')
        legacy = self.home / 'old/Resources/server'
        (legacy / 'app').mkdir(parents=True)
        (legacy / 'app/config.py').write_text('VERSION = "0.7.0"\n')
        self.assertEqual(release.status(self.runtime, legacy)['state'], 'blocked')

    def test_packaged_tampering_is_detected_before_stopping_the_service(self):
        self.legacy('0.7.0')
        (self.bundle / 'integrations/claude/hooks/register.ts').write_text('// modified')
        with self.assertRaises(ValueError):
            installer.install(self.res, self.runtime)
        self.stop.assert_not_called()
        self.assertTrue((self.runtime / 'app/old.py').is_file())

    def test_upgrade_preserves_unmanaged_files_and_keeps_old_modules_out_of_runtime(self):
        self.legacy('0.7.0')
        self.assertEqual(installer.install(self.res, self.runtime), 0)
        self.assertEqual((self.runtime / 'models/existing').read_text(), 'preserve')
        self.assertFalse((self.runtime / 'app/old.py').exists())
        self.assertEqual(len(list(self.runtime.glob('backups/*/app/old.py'))), 1)
        self.assertEqual(release.identity(self.runtime), self.expected)

    def test_failed_boot_restores_previous_payload_and_service(self):
        self.legacy('0.7.0')
        old = release.identity(self.runtime)
        service.PLIST.write_bytes(installer.plistlib.dumps(installer._job(self.runtime)))
        service.launchd_status.return_value = {'loaded': True}
        self.start.side_effect = [TimeoutError('new process failed'), None]
        with self.assertRaises(TimeoutError):
            installer.install(self.res, self.runtime)
        self.assertEqual(self.start.call_count, 2)
        self.assertEqual(self.stop.call_count, 2)
        self.assertEqual(release.identity(self.runtime), old)
        self.assertEqual((self.runtime / 'models/existing').read_text(), 'preserve')

    def test_dependency_failure_restores_previous_environment_and_marker(self):
        self.legacy('0.7.0')
        original = release.identity(self.runtime)
        python = self.runtime / 'venv/bin/python'
        python.parent.mkdir(parents=True)
        python.write_text('original')
        (self.runtime / '.req').write_text('old requirements')
        self.deps.side_effect = self.real_deps

        def fail_install(command, **kwargs):
            self.assertEqual(command[:4], [str(python), '-m', 'pip', 'install'])
            python.write_text('partially upgraded')
            raise subprocess.CalledProcessError(1, command)

        with patch.object(subprocess, 'run', side_effect=fail_install), self.assertRaises(subprocess.CalledProcessError):
            installer.install(self.res, self.runtime)
        self.assertEqual(python.read_text(), 'original')
        self.assertEqual((self.runtime / '.req').read_text(), 'old requirements')
        self.assertEqual(release.identity(self.runtime), original)
        self.start.assert_not_called()

    def test_mid_swap_rename_error_rolls_back_without_losing_previous_payload(self):
        self.legacy('0.7.0')
        old = release.identity(self.runtime)
        rename = Path.rename

        def fail_web(path, dest):
            if dest == self.runtime / 'web':
                raise OSError('simulated')
            return rename(path, dest)

        with patch.object(Path, 'rename', fail_web), self.assertRaises(OSError):
            installer.install(self.res, self.runtime)
        self.assertEqual(release.identity(self.runtime), old)
        self.start.assert_not_called()
