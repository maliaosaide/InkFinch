"""codex_setup 的干跑测试：内存里的假 launchd、假 Codex CLI 和临时 HOME，不碰真实登录项。

假机器按已安装 plist 脚本的语义模拟登录项运行：守护进程未运行时启动、核对套接字、
环境变量冲突时退出 1、否则设置两个变量；遇到墨雀不该发出的命令直接报错。断言落在
status() 的公开形状、apply() 发出的固定命令序列、备份与回滚，以及拒绝改动冲突状态。
最后一个用例用假的 codex 和 launchctl 真跑一遍 SCRIPT，证明写进 plist 的脚本本身可用。
"""

import json
import os
import plistlib
import shutil
import socket
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import codex_setup, config
from app.codex_setup import SetupError

CLI_VERSION = "0.178.0-alpha.5"
OLD_SERVER = "0.174.0-alpha.17"
UID = os.getuid()
JOB = f"gui/{UID}/{codex_setup.LABEL}"
LAUNCHCTL = codex_setup.LAUNCHCTL
FIELDS = {"id", "name", "installed", "version", "availableVersion", "state", "detail", "action"}


class Completed:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


class FakeMachine:
    """用内存状态替代 launchd 和 Codex CLI。"""

    def __init__(self, root):
        self.root = Path(root)
        self.socket = self.root / "home/.codex/app-server-control/app-server-control.sock"
        self.url = f"ws+unix://localhost{self.socket}:/rpc"
        self.calls = []
        self.loaded = False
        self.job_path = None
        self.runs = 0
        self.job_exit = "0"
        self.run_at_load = True
        self.env = {}
        self.daemon = None              # None = 守护进程未运行，否则是 daemon version 的 JSON
        self.server_version = CLI_VERSION
        self.start_fails = False
        self.bootstrap_failures = 0     # 接下来这么多次 bootstrap 会失败
        self.print_error = None         # 非空时 launchctl print 一律失败

    def start_daemon(self):
        self.daemon = {"status": "running", "backend": "pid", "managedCodexVersion": self.server_version,
                       "socketPath": str(self.socket), "cliVersion": CLI_VERSION,
                       "appServerVersion": self.server_version}
        self.socket.parent.mkdir(parents=True, exist_ok=True)
        if not self.socket.exists():
            with socket.socket(socket.AF_UNIX) as listener:
                listener.bind(str(self.socket))

    def run_job(self):
        """按已安装 plist 脚本的语义执行一次登录项。"""
        self.runs += 1
        if not (self.daemon and self.daemon["status"] == "running"):
            if self.start_fails:
                self.job_exit = "1"
                return
            self.start_daemon()
        try:
            info = self.socket.stat()
        except OSError:
            self.job_exit = "1"
            return
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != UID:
            self.job_exit = "1"
            return
        current = self.env.get("CODEX_APP_SERVER_WS_URL", "")
        if current and current != self.url:
            self.job_exit = "1"
            return
        self.env["CODEX_APP_SERVER_USE_LOCAL_DAEMON"] = "1"
        self.env["CODEX_APP_SERVER_WS_URL"] = self.url
        self.job_exit = "0"

    def launchctl(self, argv):
        sub = argv[1]
        if sub == "print":
            if self.print_error:
                return Completed(113, "", self.print_error)
            if not self.loaded:
                return Completed(113, "", 'Bad request.\nCould not find service "'
                                 f'"{codex_setup.LABEL}" in domain for user gui: {UID}')
            return Completed(0, f"{JOB} = {{\n\tactive count = 0\n\tpath = {self.job_path}\n"
                                f"\ttype = LaunchAgent\n\tstate = not running\n\n\tprogram = /bin/sh\n"
                                f"\truns = {self.runs}\n\tlast exit code = {self.job_exit}\n}}\n")
        if sub == "getenv":
            return Completed(0, self.env.get(argv[2], "") + "\n")
        if sub == "bootstrap":
            if self.bootstrap_failures:
                self.bootstrap_failures -= 1
                return Completed(5, "", "Bootstrap failed: 5: Input/output error")
            self.loaded, self.job_path, self.runs = True, argv[3], 0
            if self.run_at_load:
                self.run_job()
            return Completed(0)
        if sub == "kickstart":
            self.run_job()
            return Completed(0)
        if sub == "bootout":
            self.loaded = False
            return Completed(0)
        raise AssertionError(f"意外的 launchctl 命令 {argv}")

    def run(self, argv, timeout=10):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        if argv[0] == LAUNCHCTL:
            return self.launchctl(argv)
        if argv[1:] == ["app-server", "daemon", "version"]:
            return Completed(0, json.dumps(self.daemon)) if self.daemon else Completed(1)
        if argv[1:] == ["--version"]:
            return Completed(0, f"codex-cli {CLI_VERSION}\n")
        # daemon start / update / restart / stop 只允许由登录项脚本发出，墨雀自己不能调用。
        raise AssertionError(f"意外或被禁止的命令 {argv}")

    def changes(self):
        return [c for c in self.calls if c[0] == LAUNCHCTL and c[1] not in ("print", "getenv")]


class SetupCase(unittest.TestCase):
    def setUp(self):
        # 套接字路径有长度上限，临时目录放在 /tmp 下用短前缀。
        root = Path(tempfile.mkdtemp(prefix="codex-setup-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        self.root = root
        self.machine = FakeMachine(root)
        app = root / "Applications/ChatGPT.app"
        cli = app / "Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
        (app / "Contents").mkdir(parents=True)
        (app / "Contents/Info.plist").write_bytes(b"")
        cli.parent.mkdir(parents=True)
        cli.write_text("#!/bin/sh\n")
        cli.chmod(0o755)
        self.app, self.cli = app, cli
        self.agents = root / "home/Library/LaunchAgents"
        self.agents.mkdir(parents=True)
        self.plist = self.agents / f"{codex_setup.LABEL}.plist"
        for target, value in (("HOME", root / "home"), ("SYSTEM_AGENTS", root / "SystemAgents"),
                              ("APPS", ((app, cli.relative_to(app)),)), ("RETRY_DELAY", 0)):
            self.enterContext(patch.object(codex_setup, target, value))
        self.enterContext(patch.object(config, "APP_DIR", root / "agentdesk"))
        self.enterContext(patch.object(codex_setup, "_run", self.machine.run))

    def write_plist(self, script=codex_setup.SCRIPT):
        template = codex_setup._template(self.cli)
        template["ProgramArguments"][2] = script
        self.plist.write_bytes(plistlib.dumps(template))
        self.plist.chmod(0o600)
        return self.plist.read_bytes()

    def configure(self):
        """已完全配置好的机器：当前 plist、已加载、环境变量齐全、守护进程运行中。"""
        self.write_plist()
        machine = self.machine
        machine.loaded, machine.job_path, machine.runs, machine.job_exit = True, str(self.plist), 1, "0"
        machine.start_daemon()
        machine.env = {"CODEX_APP_SERVER_USE_LOCAL_DAEMON": "1", "CODEX_APP_SERVER_WS_URL": machine.url}

    def assertConflict(self, expected):
        result = codex_setup.status()
        self.assertEqual((result["state"], result["action"]), ("conflict", None))
        self.assertIn(expected, result["detail"])
        self.assertTrue(result["detail"].endswith("墨雀不会改动这些设置，请先手动处理。"))
        snapshot = self.plist.read_bytes() if self.plist.exists() else None
        self.machine.calls.clear()
        with self.assertRaises(SetupError) as caught:
            codex_setup.apply()
        self.assertEqual(str(caught.exception), result["detail"])
        self.assertEqual(self.machine.changes(), [])
        self.assertEqual(self.plist.read_bytes() if self.plist.exists() else None, snapshot)


class StatusTests(SetupCase):
    def test_ready_is_read_only_and_apply_does_nothing(self):
        self.configure()
        result = codex_setup.status()
        self.assertEqual(set(result), FIELDS)
        self.assertEqual((result["id"], result["name"], result["installed"], result["version"],
                          result["availableVersion"], result["state"], result["action"]),
                         ("codex", "Codex 桌面版", True, CLI_VERSION, None, "ready", None))
        self.assertIn("共享 App Server 已运行", result["detail"])
        self.assertIn("完全退出后重新打开", result["detail"])
        self.assertEqual([c for c in self.machine.calls if c[0] != LAUNCHCTL],
                         [[str(self.cli), "app-server", "daemon", "version"]])
        self.assertEqual({c[1] for c in self.machine.calls if c[0] == LAUNCHCTL}, {"print", "getenv"})
        self.machine.calls.clear()
        self.assertEqual(codex_setup.apply(), result)
        self.assertEqual(self.machine.changes(), [])

    def test_missing_app(self):
        shutil.rmtree(self.app)
        result = codex_setup.status()
        self.assertEqual((result["state"], result["installed"], result["version"], result["action"]),
                         ("missing", False, None, None))
        self.assertFalse([c for c in self.machine.calls if c[0] != LAUNCHCTL])

    def test_app_without_bundled_cli_is_unavailable(self):
        self.cli.unlink()
        result = codex_setup.status()
        self.assertEqual((result["state"], result["installed"], result["version"], result["action"]),
                         ("unavailable", True, None, None))
        with self.assertRaises(SetupError):
            codex_setup.apply()
        self.assertFalse(self.plist.exists())

    def test_launchd_unreachable_is_unavailable(self):
        self.machine.print_error = "Could not find domain for user gui: 501"
        result = codex_setup.status()
        self.assertEqual((result["state"], result["installed"]), ("unavailable", True))
        with self.assertRaises(SetupError) as caught:
            codex_setup.apply()
        self.assertIn("无法查询 launchd", str(caught.exception))
        self.assertFalse(self.plist.exists())

    def test_older_daemon_is_ready_with_non_blocking_advisory(self):
        self.machine.server_version = OLD_SERVER
        self.configure()
        result = codex_setup.status()
        self.assertEqual((result["state"], result["version"], result["availableVersion"], result["action"]),
                         ("ready", CLI_VERSION, None, None))
        self.assertIn(OLD_SERVER, result["detail"])
        self.assertIn(CLI_VERSION, result["detail"])
        self.assertIn("不会更新守护进程", result["detail"])
        self.assertNotIn("daemon update", result["detail"])
        self.machine.calls.clear()
        self.assertEqual(codex_setup.apply(), result)
        self.assertEqual(self.machine.changes(), [])

    def test_socket_problems_are_repairable(self):
        self.configure()
        self.machine.socket.unlink()
        result = codex_setup.status()
        self.assertEqual((result["state"], result["action"]), ("repair", "修复"))
        self.assertIn("找不到当前用户的 Codex 共享套接字", result["detail"])
        self.machine.socket.write_text("not a socket")
        self.assertIn("不是套接字", codex_setup.status()["detail"])
        self.machine.socket.unlink()
        self.machine.start_daemon()
        with patch.object(os, "getuid", return_value=UID + 1):
            self.assertEqual(codex_setup._socket_problem(self.machine.socket), "Codex 共享套接字不属于当前用户")


class ConflictTests(SetupCase):
    def test_foreign_ws_url_blocks_everything(self):
        self.machine.start_daemon()
        self.machine.env = {"CODEX_APP_SERVER_WS_URL": "ws+unix://localhost/elsewhere:/rpc"}
        self.assertConflict("CODEX_APP_SERVER_WS_URL 已被设为其他地址")
        self.assertFalse(self.plist.exists())

    def test_same_label_but_unrelated_program_is_not_ours(self):
        self.configure()
        self.write_plist('printf custom')
        self.assertConflict('不是墨雀生成的登录项')

    def test_unowned_values_and_files_are_conflicts(self):
        cases = {
            "CODEX_APP_SERVER_FORCE_CLI 已设置": lambda: self.machine.env.update(CODEX_APP_SERVER_FORCE_CLI="1"),
            "CODEX_HOME 已指向非默认目录": lambda: self.machine.env.update(CODEX_HOME="/tmp/other"),
            "不是墨雀生成的登录项": lambda: self.plist.write_bytes(b"not a plist"),
            "不是墨雀生成的登录项": lambda: self.plist.write_bytes(plistlib.dumps({"Label": "com.other"})),
            f"是从 {self.agents / 'other.plist'} 注册的": lambda: setattr(self.machine, "job_path", str(self.agents / "other.plist")),
            "正在监听其他套接字": lambda: self.machine.daemon.update(socketPath="/tmp/other.sock"),
            "其他登录项也在设置 Codex 连接：com.local.codex.plist、com.system.plist": lambda: (
                (self.agents / "com.local.codex.plist").write_bytes(b"<string>CODEX_APP_SERVER_WS_URL</string>"),
                (self.root / "SystemAgents").mkdir(),
                (self.root / "SystemAgents/com.system.plist").write_bytes(b"CODEX_APP_SERVER_FORCE_CLI")),
        }
        for expected, arrange in cases.items():
            with self.subTest(expected=expected):
                self.configure()
                arrange()
                self.assertConflict(expected)
                (self.agents / "com.local.codex.plist").unlink(missing_ok=True)
                shutil.rmtree(self.root / "SystemAgents", ignore_errors=True)
        # 值为 0 的 FORCE_CLI 和默认的 CODEX_HOME 不算冲突
        self.configure()
        self.machine.env.update(CODEX_APP_SERVER_FORCE_CLI="0", CODEX_HOME=str(codex_setup.HOME / ".codex"))
        self.assertEqual(codex_setup.status()["state"], "ready")


class ApplyTests(SetupCase):
    def test_fresh_install_creates_login_job_that_configures_env(self):
        self.machine.start_daemon()                     # 守护进程已在跑，只缺登录项和环境变量
        before = codex_setup.status()
        self.assertEqual((before["state"], before["action"]), ("repair", "配置"))
        self.assertIn("登录项未创建", before["detail"])
        self.assertIn("CODEX_APP_SERVER_WS_URL 未设置", before["detail"])
        self.machine.calls.clear()
        self.assertEqual(codex_setup.apply()["state"], "ready")
        self.assertEqual(plistlib.loads(self.plist.read_bytes()), codex_setup._template(self.cli))
        self.assertEqual(stat.S_IMODE(self.plist.stat().st_mode), 0o600)
        self.assertEqual(self.machine.env, {"CODEX_APP_SERVER_USE_LOCAL_DAEMON": "1",
                                            "CODEX_APP_SERVER_WS_URL": self.machine.url})
        self.assertEqual(self.machine.changes(), [[LAUNCHCTL, "bootstrap", f"gui/{UID}", str(self.plist)]])
        self.assertTrue(self.machine.loaded)
        self.assertFalse((self.root / "agentdesk").exists())    # 没有旧文件就不建备份

    def test_fresh_install_starts_daemon_through_login_job_only(self):
        self.assertIsNone(self.machine.daemon)
        self.assertEqual(codex_setup.apply()["state"], "ready")
        self.assertEqual(self.machine.daemon["status"], "running")
        self.assertTrue(stat.S_ISSOCK(self.machine.socket.stat().st_mode))
        self.assertEqual(self.machine.changes(), [[LAUNCHCTL, "bootstrap", f"gui/{UID}", str(self.plist)]])

    def test_lost_env_is_repaired_by_kickstart_without_rewriting_plist(self):
        self.configure()
        original = self.plist.read_bytes()
        self.machine.env = {}
        before = codex_setup.status()
        self.assertEqual((before["state"], before["action"]), ("repair", "修复"))
        self.machine.calls.clear()
        self.assertEqual(codex_setup.apply()["state"], "ready")
        self.assertEqual(self.machine.changes(), [[LAUNCHCTL, "kickstart", JOB]])
        self.assertEqual(self.plist.read_bytes(), original)
        self.assertEqual(self.machine.runs, 2)

    def test_unloaded_login_job_is_bootstrapped_without_rewriting_plist(self):
        self.configure()
        original = self.plist.read_bytes()
        self.machine.loaded = False
        self.assertIn("登录项未加载到 launchd", codex_setup.status()["detail"])
        self.assertEqual(codex_setup.apply()["state"], "ready")
        self.assertEqual(self.machine.changes(), [[LAUNCHCTL, "bootstrap", f"gui/{UID}", str(self.plist)]])
        self.assertEqual(self.plist.read_bytes(), original)

    def test_older_login_job_revision_is_outdated_and_updated_with_backup(self):
        self.configure()
        old = self.write_plist(codex_setup.SCRIPT + "\n# older revision\n")
        before = codex_setup.status()
        self.assertEqual((before["state"], before["action"]), ("outdated", "更新"))
        self.assertIn("连接已配置", before["detail"])
        self.assertIn("旧版本", before["detail"])
        self.assertEqual(codex_setup.apply()["state"], "ready")
        backups = list((self.root / "agentdesk/backups").iterdir())
        self.assertEqual([b.read_bytes() for b in backups], [old])
        self.assertEqual(stat.S_IMODE(backups[0].stat().st_mode), 0o600)
        self.assertEqual(plistlib.loads(self.plist.read_bytes()), codex_setup._template(self.cli))
        self.assertEqual(self.machine.changes(), [[LAUNCHCTL, "bootout", JOB],
                                                  [LAUNCHCTL, "bootstrap", f"gui/{UID}", str(self.plist)]])
        self.assertTrue(self.machine.loaded)

    def test_failed_daemon_start_raises_and_keeps_login_job_for_retry(self):
        self.machine.start_fails = True
        with self.assertRaises(SetupError) as caught:
            codex_setup.apply()
        message = str(caught.exception)
        self.assertIn("退出码 1", message)
        self.assertIn("守护进程未运行", message)
        self.assertEqual(plistlib.loads(self.plist.read_bytes()), codex_setup._template(self.cli))
        self.assertTrue(self.machine.loaded)

    def test_bootstrap_failure_rolls_back_previous_file_and_registration(self):
        self.configure()
        old = self.write_plist(codex_setup.SCRIPT.split('\nsocket=')[0] +
                               '\nexec /bin/launchctl setenv CODEX_APP_SERVER_USE_LOCAL_DAEMON 1')
        self.machine.bootstrap_failures = codex_setup.RETRIES
        with self.assertRaises(SetupError) as caught:
            codex_setup.apply()
        message = str(caught.exception)
        self.assertIn("Bootstrap failed: 5: Input/output error", message)
        self.assertIn("已恢复", message)
        self.assertEqual(self.plist.read_bytes(), old)
        self.assertTrue(self.machine.loaded)
        self.assertEqual(self.machine.job_path, str(self.plist))

    def test_fresh_install_bootstrap_failure_removes_new_file(self):
        self.machine.bootstrap_failures = codex_setup.RETRIES
        with self.assertRaises(SetupError):
            codex_setup.apply()
        self.assertFalse(self.plist.exists())
        self.assertFalse(self.machine.loaded)

    def test_login_job_that_never_runs_times_out_without_rollback(self):
        self.machine.run_at_load = False
        self.enterContext(patch.object(codex_setup, "JOB_TIMEOUT", 0))
        self.enterContext(patch.object(codex_setup, "POLL", 0))
        with self.assertRaises(SetupError) as caught:
            codex_setup.apply()
        self.assertIn("运行超时", str(caught.exception))
        self.assertEqual(plistlib.loads(self.plist.read_bytes()), codex_setup._template(self.cli))


FAKE_CODEX = r"""#!/bin/sh
case "$1 $2 $3" in
  "app-server daemon version") [ -S "$SOCK" ] && echo '{"status":"running"}' || exit 1 ;;
  "app-server daemon start") /usr/bin/python3 -c 'import socket,sys; socket.socket(socket.AF_UNIX).bind(sys.argv[1])' "$SOCK" ;;
  *) exit 2 ;;
esac
"""

FAKE_LAUNCHCTL = r"""#!/bin/sh
case "$1" in
  getenv) grep "^$2=" "$STORE" | tail -n 1 | cut -d= -f2- ;;
  setenv) printf '%s=%s\n' "$2" "$3" >> "$STORE" ;;
  *) exit 2 ;;
esac
"""


class ScriptDryRun(unittest.TestCase):
    """用假的 codex 和 launchctl 真跑一遍 SCRIPT（只把 /bin/launchctl 换成假路径）。"""

    def test_script_configures_both_variables_only_when_socket_and_env_allow(self):
        root = Path(tempfile.mkdtemp(prefix="codex-script-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        home, bin_dir, store = root / "home", root / "bin", root / "env"
        (home / ".codex/app-server-control").mkdir(parents=True)
        bin_dir.mkdir()
        sock = home / ".codex/app-server-control/app-server-control.sock"
        for name, body in (("codex", FAKE_CODEX), ("launchctl", FAKE_LAUNCHCTL)):
            (bin_dir / name).write_text(body)
            (bin_dir / name).chmod(0o755)
        self.assertEqual(codex_setup.SCRIPT.count("/bin/launchctl"), 3)
        script = codex_setup.SCRIPT.replace("/bin/launchctl", '"$FAKE_LAUNCHCTL"')
        env = {"HOME": str(home), "SOCK": str(sock), "STORE": str(store),
               "FAKE_LAUNCHCTL": str(bin_dir / "launchctl"), "PATH": "/usr/bin:/bin"}

        def run():
            return subprocess.run([codex_setup.SH, "-c", script, codex_setup.LABEL, str(bin_dir / "codex")],
                                  env=env, capture_output=True, text=True, timeout=10)

        url = f"ws+unix://localhost{sock}:/rpc"
        store.write_text("")
        done = run()
        self.assertEqual((done.returncode, done.stderr), (0, ""), done)
        self.assertTrue(stat.S_ISSOCK(sock.stat().st_mode))               # 守护进程未运行时由 daemon start 拉起
        self.assertEqual(store.read_text().splitlines(),
                         ["CODEX_APP_SERVER_USE_LOCAL_DAEMON=1", f"CODEX_APP_SERVER_WS_URL={url}"])
        # 已被别处设置的地址：退出 1，一个变量都不改。
        store.write_text("CODEX_APP_SERVER_WS_URL=ws+unix://localhost/other:/rpc\n")
        self.assertEqual(run().returncode, 1)
        self.assertEqual(store.read_text().splitlines(), ["CODEX_APP_SERVER_WS_URL=ws+unix://localhost/other:/rpc"])
        # 相同地址：幂等。
        store.write_text(f"CODEX_APP_SERVER_WS_URL={url}\n")
        self.assertEqual(run().returncode, 0)
        # 套接字路径上不是套接字：退出 1，不设置变量。
        sock.unlink()
        sock.write_text("")
        store.write_text("")
        self.assertEqual(run().returncode, 1)
        self.assertEqual(store.read_text(), "")


if __name__ == "__main__":
    unittest.main()
