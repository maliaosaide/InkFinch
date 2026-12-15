"""本机管理入口：配对窗口、设备撤销、识别引擎与后台安装。

状态全部在临时目录下，与 ~/.agentdesk 的真实数据隔离。安装任务只用替身 Popen 并断言确切的
argv：从不运行真实脚本、不下载、不联网、不读钥匙串（setUp 里把 subprocess.run / Popen 都默认禁止）。
"""

import base64
import json
import os
import signal
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    from app import config, devices as dev, voice_admin
    from app.devices import AuthError, DeviceManager, ensure_certificate
    from app.voice_admin import AdminError, VoiceAdmin
    DEPS = ""
except ImportError as error:
    DEPS = f"管理入口依赖未安装（{error.name}），跳过管理入口测试"

requires = unittest.skipUnless(not DEPS, DEPS)

FAKE_KEY = "sk-unit-test-not-a-real-key"
TIMEOUT_MESSAGE = "安装超时已中止，请在终端运行 setup-asr.sh --download 查看原因"


def _key():
    key = ec.generate_private_key(ec.SECP256R1())
    public = base64.b64encode(key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode()
    return key, public


def _sign(key, message):
    return base64.b64encode(key.sign(message.encode(), ec.ECDSA(hashes.SHA256()))).decode()


class FakeProcess:
    """替身 Popen：由测试决定脚本何时结束、输出什么、是否卡住。"""

    def __init__(self, pid, *, code=0, out="", err="", gate=None, hang=False):
        self.pid, self.returncode, self.killed = pid, None, False
        self.code, self.out, self.err, self.gate, self.hang = code, out, err, gate, hang
        self.timeouts = []

    def communicate(self, timeout=None):
        self.timeouts.append(timeout)
        if self.hang and len(self.timeouts) == 1:
            raise subprocess.TimeoutExpired("bash", timeout)
        if self.gate is not None:
            self.gate.wait(5)
        self.returncode = self.code
        return self.out, self.err

    def kill(self):
        self.killed = True
        self.returncode = -9


class AdminCase(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.voice_dir, self.model_dir = tmp / "voice", tmp / "model"
        self.enterContext(patch.object(config, "VOICE_DIR", self.voice_dir))
        config.voice_dir(create=True)
        # 本机模型是否就绪的判定可控制：模型目录在临时目录里，mlx_audio 的有无由替身决定。
        self.enterContext(patch.dict(os.environ, {"INKFINCH_ASR_MODEL": str(self.model_dir),
                                                  "INKFINCH_DEEPSEEK_API_KEY": FAKE_KEY}))
        self.enterContext(patch.object(voice_admin, "_mlx_installed", return_value=True))
        # 证书生成不解析本机主机名；任何子进程（钥匙串、安装脚本）默认一律禁止。
        self.enterContext(patch.object(dev, "_lan_ips", return_value=[]))
        self.enterContext(patch.object(subprocess, "run", side_effect=AssertionError("不该启动子进程")))
        self.enterContext(patch.object(voice_admin.subprocess, "Popen", side_effect=AssertionError("不该启动安装")))


@requires
class FingerprintTests(AdminCase):
    def test_fingerprint_comes_from_disk_and_never_rotates(self):
        before = ensure_certificate()
        with patch.object(dev, "ensure_certificate", side_effect=AssertionError("配对时不能生成或轮换证书")):
            for create in (False, True):
                self.assertEqual(voice_admin.current_fingerprint(create), dev.cert_fingerprint(before))
                self.assertEqual(voice_admin.current_fingerprint(create), dev.cert_fingerprint(before))
        self.assertEqual((self.voice_dir / "tls.pem").read_bytes(), before)

    def test_missing_certificate_is_an_error_unless_the_cli_needs_a_first_one(self):
        with patch.object(dev, "ensure_certificate", side_effect=AssertionError("不能生成证书")):
            with self.assertRaises(AdminError) as caught:
                voice_admin.current_fingerprint()
        self.assertEqual(caught.exception.status, 503)
        self.assertEqual(voice_admin.current_fingerprint(create_missing=True),
                         dev.cert_fingerprint((self.voice_dir / "tls.pem").read_bytes()))

    def test_corrupt_certificate_is_a_safe_error(self):
        for bad in (b"not a certificate", b"-----BEGIN CERTIFICATE-----\nzzz\n-----END CERTIFICATE-----"):
            with self.subTest(bad=bad):
                (self.voice_dir / "tls.pem").write_bytes(bad)
                with self.assertRaises(AdminError) as caught:
                    voice_admin.current_fingerprint()
                self.assertEqual(caught.exception.status, 503)
                self.assertNotIn("zzz", str(caught.exception))


@requires
class SnapshotTests(AdminCase):
    def test_snapshot_reports_the_contract_fields(self):
        ensure_certificate()
        manager = DeviceManager()
        admin = VoiceAdmin(manager)
        snap = admin.snapshot()
        self.assertEqual(sorted(snap), ["devices", "fingerprint", "installError", "installed",
                                        "installing", "pairing", "provider"])
        self.assertEqual((snap["provider"], snap["installed"], snap["devices"], snap["installing"],
                          snap["installError"], snap["pairing"]), ("qwen", False, [], False, None, False))
        self.assertEqual(snap["fingerprint"], dev.cert_fingerprint())
        # 就绪判定与识别时一致：目录里有 model.safetensors，且 mlx_audio 可导入。
        self.model_dir.mkdir()
        Path(self.model_dir, "model.safetensors").write_bytes(b"")
        self.assertTrue(admin.snapshot()["installed"])
        with patch.object(voice_admin, "_mlx_installed", return_value=False):
            self.assertFalse(admin.snapshot()["installed"])
        with patch.dict(os.environ, {"INKFINCH_ASR_MODEL": "relative/path"}):
            self.assertFalse(admin.snapshot()["installed"])
        # 只列有效设备，字段与菜单栏解码的一致。
        device_id = manager.pair(admin.pair()["code"], _key()[1])
        (device,) = admin.snapshot()["devices"]
        self.assertEqual((device["id"], device["name"], sorted(device)), (device_id, "设备 1", ["createdAt", "id", "name"]))
        self.assertGreater(device["createdAt"], 0)
        self.assertFalse(admin.snapshot()["pairing"])      # 手机配对成功后窗口已关闭

    def test_snapshot_without_certificate_still_reports_the_rest(self):
        self.voice_dir.rmdir()
        snap = VoiceAdmin(DeviceManager()).snapshot()
        self.assertEqual((snap["fingerprint"], snap["pairing"], snap["devices"]), (None, False, []))


@requires
class PairingTests(AdminCase):
    def test_pair_shows_the_live_fingerprint_and_opens_a_window_the_phone_can_redeem(self):
        ensure_certificate()
        manager = DeviceManager()
        admin = VoiceAdmin(manager)
        began = time.time()
        offer = admin.pair()
        self.assertEqual(sorted(offer), ["code", "expires", "fingerprint"])
        self.assertEqual(offer["fingerprint"], dev.cert_fingerprint())
        self.assertRegex(offer["code"], r"^\d{6}$")
        self.assertIsInstance(offer["expires"], int)
        self.assertTrue(began + dev.PAIR_TTL - 5 <= offer["expires"] <= time.time() + dev.PAIR_TTL)
        self.assertNotIn(offer["code"], (self.voice_dir / "pair.json").read_text())   # 磁盘只存摘要
        self.assertTrue(admin.snapshot()["pairing"])
        self.assertTrue(manager.pair(offer["code"], _key()[1]))                      # 真实的 DeviceManager 兑换
        self.assertFalse(admin.snapshot()["pairing"])

    def test_reopening_replaces_the_window(self):
        ensure_certificate()
        manager = DeviceManager()
        admin = VoiceAdmin(manager)
        with patch.object(dev.secrets, "randbelow", side_effect=[111111, 222222]):
            first, second = admin.pair(), admin.pair()
        self.assertEqual((first["code"], second["code"]), ("111111", "222222"))
        self.assertEqual(first["fingerprint"], second["fingerprint"])
        with self.assertRaises(AuthError):
            manager.pair(first["code"], _key()[1])        # 旧码随旧窗口作废
        self.assertTrue(manager.pair(second["code"], _key()[1]))

    def test_pair_without_a_certificate_opens_no_window(self):
        admin = VoiceAdmin(DeviceManager())
        with patch.object(dev, "ensure_certificate", side_effect=AssertionError("配对时不能生成或轮换证书")):
            with self.assertRaises(AdminError) as caught:
                admin.pair()
        self.assertEqual(caught.exception.status, 503)
        self.assertFalse(dev.pairing_active())
        self.assertFalse((self.voice_dir / "pair.json").exists())

    def test_cancel_closes_the_window_and_is_idempotent(self):
        ensure_certificate()
        manager = DeviceManager()
        admin = VoiceAdmin(manager)
        offer = admin.pair()
        self.assertFalse(admin.cancel_pair()["pairing"])
        self.assertFalse(dev.pairing_active())
        with self.assertRaises(AuthError):
            manager.pair(offer["code"], _key()[1])
        self.assertFalse(admin.cancel_pair()["pairing"])     # 没有窗口时再取消也无妨

    def test_admin_actions_wait_for_the_device_manager_lock(self):
        ensure_certificate()
        manager = DeviceManager()
        admin = VoiceAdmin(manager)
        admin.pair()
        done = threading.Event()

        def cancel():
            admin.cancel_pair()
            done.set()

        with manager._lock:                                  # 手机端正在 pair / revoke
            threading.Thread(target=cancel).start()
            self.assertFalse(done.wait(0.2))
        self.assertTrue(done.wait(5))
        self.assertFalse(dev.pairing_active())


@requires
class DeviceTests(AdminCase):
    def test_revoke_invalidates_the_live_session_and_hides_the_device(self):
        ensure_certificate()
        manager = DeviceManager()
        admin = VoiceAdmin(manager)
        key, public = _key()
        device_id = manager.pair(admin.pair()["code"], public)
        token, _ = manager.auth(device_id, _sign(key, manager.challenge(device_id)))
        self.assertEqual(len(admin.snapshot()["devices"]), 1)
        self.assertEqual(admin.revoke(device_id)["devices"], [])
        with self.assertRaises(AuthError):
            manager.authenticate(token)                     # 共用同一个 DeviceManager：立即生效
        self.assertFalse(manager.revoke(device_id))
        for bad in (device_id, "dev_missing", "", None, 123):
            with self.subTest(bad=bad), self.assertRaises(AdminError) as caught:
                admin.revoke(bad)
            self.assertEqual(caught.exception.status, 404 if isinstance(bad, str) and bad else 400)

    def test_set_provider_round_trips_and_never_touches_the_keychain(self):
        admin = VoiceAdmin(DeviceManager())
        self.assertEqual(admin.set_provider("deepseek")["provider"], "deepseek")
        self.assertEqual((self.voice_dir / "provider").read_text(), "deepseek")
        self.assertEqual(stat.S_IMODE((self.voice_dir / "provider").stat().st_mode), 0o600)
        self.assertEqual(admin.set_provider("qwen")["provider"], "qwen")
        for bad in ("cloud", "", None, ["qwen"]):
            with self.subTest(bad=bad), self.assertRaises(AdminError) as caught:
                admin.set_provider(bad)
            self.assertEqual((caught.exception.status, caught.exception.detail), (400, "识别引擎只认 qwen / deepseek"))
        self.assertEqual(config.asr_provider(), "qwen")

    def test_private_directory_with_wrong_mode_is_refused_with_a_safe_message(self):
        self.voice_dir.chmod(0o750)
        admin = VoiceAdmin(DeviceManager())
        with self.assertRaises(AdminError) as caught:
            admin.set_provider("deepseek")
        self.assertEqual((caught.exception.status, caught.exception.detail), (500, "语音回复目录必须仅当前用户可访问"))
        with self.assertRaises(AdminError) as caught:
            voice_admin.open_pairing(create_missing_cert=True)
        self.assertEqual(caught.exception.detail, "语音回复目录必须仅当前用户可访问")
        self.assertFalse((self.voice_dir / "pair.json").exists())   # 取不到指纹就不留窗口
        self.assertFalse((self.voice_dir / "provider").exists())
        self.assertNotIn(str(self.voice_dir), caught.exception.detail)   # 错误里不带本机路径


@requires
class InstallTests(AdminCase):
    def setUp(self):
        super().setUp()
        self.admin = VoiceAdmin(DeviceManager())
        self.processes = []

    def _popen(self, **options):
        def popen(argv, **kwargs):
            process = FakeProcess(4242, **options)
            process.argv, process.kwargs = argv, kwargs
            self.processes.append(process)
            return process
        return patch.object(voice_admin.subprocess, "Popen", popen)

    def _wait(self):
        deadline = time.monotonic() + 5
        while self.admin.snapshot()["installing"] and time.monotonic() < deadline:
            time.sleep(0.01)
        return self.admin.snapshot()

    def test_the_fixed_script_is_the_one_in_the_repo_or_the_runtime(self):
        script = voice_admin._setup_script()
        here = Path(voice_admin.__file__).resolve().parent
        self.assertIn(script, (here.parent / "scripts" / "setup-asr.sh", here.parent.parent / "scripts" / "setup-asr.sh"))
        self.assertTrue(script.is_file())

    def test_install_runs_the_fixed_script_with_the_fixed_download_flag_and_returns_at_once(self):
        gate = threading.Event()
        with patch.dict(os.environ, {"INKFINCH_ASR_MODEL": "relative/path"}):
            with self._popen(gate=gate):
                began = time.monotonic()
                snap = self.admin.install_model()
                self.assertLess(time.monotonic() - began, 1)
                self.assertEqual((snap["installing"], snap["installError"]), (True, None))
                (process,) = self.processes
                # 固定的脚本、固定的 --download，没有别的参数，也不接收任何路径。
                self.assertEqual(process.argv, ["/bin/bash", str(voice_admin._setup_script()), "--download"])
                self.assertTrue(process.kwargs["start_new_session"])
                self.assertEqual(process.kwargs["stdin"], subprocess.DEVNULL)
                self.assertLessEqual(set(process.kwargs["env"]), set(voice_admin.INSTALL_ENV) | {"INKFINCH_ASR_MODEL"})
                self.assertEqual(process.kwargs["env"]["HOME"], os.environ["HOME"])
                self.assertNotIn("INKFINCH_ASR_MODEL", process.kwargs["env"])       # 相对路径不传给脚本
                self.assertNotIn(FAKE_KEY, json.dumps(process.kwargs["env"]))       # 密钥不进子进程
                self.assertTrue(self.admin.snapshot()["installing"])
                gate.set()
        snap = self._wait()
        self.assertEqual((snap["installing"], snap["installError"]), (False, None))

    def test_install_forwards_an_absolute_local_model_setting(self):
        with self._popen(gate=threading.Event()):
            self.admin.install_model()
            (process,) = self.processes
            self.assertEqual(process.kwargs["env"]["INKFINCH_ASR_MODEL"], str(self.model_dir))
            process.gate.set()
        self._wait()

    def test_concurrent_requests_start_exactly_one_job(self):
        gate, errors = threading.Event(), []

        def start():
            try:
                self.admin.install_model()
            except AdminError as error:
                errors.append(error.status)

        with self._popen(gate=gate):
            threads = [threading.Thread(target=start) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)
            self.assertEqual(len(self.processes), 1)
            self.assertEqual(errors, [409] * 7)
            gate.set()
        self.assertEqual(self._wait()["installError"], None)
        with self._popen():                     # 结束后可以再跑（例如修复安装）
            self.admin.install_model()
        self.assertEqual(len(self.processes), 2)
        self._wait()

    def test_failures_become_safe_messages_without_script_output(self):
        # (脚本 stdout, 脚本 stderr, 给操作者的提示)
        cases = [
            ("", "指定的模型目录不存在",
             "INKFINCH_ASR_MODEL 指定的模型目录不存在，请检查后重试"),
            ("", "模型文件校验失败：model.safetensors",
             "模型文件校验失败，下载或本机副本不完整，请重新安装"),
            ("", "本机识别需要 Apple Silicon，DeepSeek 仍可使用。",
             "本机识别需要 Apple Silicon，仍可使用 DeepSeek 云端识别"),
            ("", "请先安装墨雀后台服务", "后台服务安装不完整，请重新运行 install-server.sh"),
            ("setup-asr: 自检，加载模型", "模型自检失败，请把上面的输出发给维护者。",
             "模型自检失败，请在终端运行 setup-asr.sh --download 查看完整输出"),
            ("", "  % Total    % Received % Xferd  Average Speed   Time    Time     Time  Current\n"
                 "                                 Dload  Upload   Total   Spent    Left  Speed\n"
                 "curl: (28) Operation too slow. Last 1000 bytes received 540 seconds ago\n"
                 "curl: (56)Recv failure: Connection reset by peer\n"
                 "  0 2399M    0 12.3M    0     0  12456      0  54:32:09  0:00:54  54:32:09",
             "模型下载失败，请检查网络后重试"),
            ("", "ERROR: Could not find a version that satisfies the requirement mlx-audio==0.6.5 (from versions: none)\n"
                 "ERROR: No matching distribution found for mlx-audio==0.6.5\n"
                 "WARNING: There was an error checking the latest version of pip.",
             "识别依赖安装失败，请在终端运行 setup-asr.sh --download 查看完整输出"),
            ("setup-asr: 自检，加载模型",
             "cp: /Users/someone/private/model.safetensors: No such file or directory\npython: can't open file",
             "本机识别安装失败，请在终端运行 setup-asr.sh --download 查看完整输出"),
        ]
        for out, err, expected in cases:
            with self.subTest(err=err):
                with self._popen(code=1, out=out, err=err):
                    self.admin.install_model()
                snap = self._wait()
                self.assertEqual((snap["installing"], snap["installError"]), (False, expected))
                for private in ("/Users/someone", "private", "Could not find", "维护者"):
                    self.assertNotIn(private, json.dumps(snap, ensure_ascii=False))
        with self._popen():                     # 成功一次会清掉之前的错误
            self.admin.install_model()
        self.assertIsNone(self._wait()["installError"])

    def test_a_hung_install_is_killed_and_reported(self):
        with self._popen(hang=True), patch.object(voice_admin.os, "killpg") as killpg:
            self.admin.install_model()
            snap = self._wait()
        killpg.assert_called_once_with(4242, signal.SIGKILL)
        self.assertEqual(self.processes[0].timeouts, [voice_admin.INSTALL_TIMEOUT_SEC, None])
        self.assertEqual((snap["installing"], snap["installError"]), (False, TIMEOUT_MESSAGE))
        self.assertFalse(self.processes[0].killed)

    def test_an_unexpected_worker_failure_clears_the_guard_and_prints_nothing(self):
        reported = []

        def popen(argv, **kwargs):
            process = FakeProcess(4242)
            process.communicate = lambda timeout=None: (_ for _ in ()).throw(RuntimeError("private detail /Users/x"))
            return process

        with patch.object(voice_admin.subprocess, "Popen", popen), \
                patch.object(threading, "excepthook", side_effect=lambda args: reported.append(args)):
            self.admin.install_model()
            snap = self._wait()
        self.assertEqual(reported, [])                      # 线程默认的异常输出（会进 err 日志）没有被触发
        self.assertEqual((snap["installing"], snap["installError"]),
                         (False, "本机识别安装失败，请在终端运行 setup-asr.sh --download 查看完整输出"))

    def test_spawn_failures_do_not_poison_the_guard(self):
        with patch.object(voice_admin.subprocess, "Popen", side_effect=OSError("[Errno 2] /Users/x/private")):
            with self.assertRaises(AdminError) as caught:
                self.admin.install_model()
        self.assertEqual((caught.exception.status, self.admin.snapshot()["installing"]), (500, False))
        self.assertNotIn("/Users/x", str(caught.exception))
        with patch.object(voice_admin, "_setup_script", return_value=None), \
                patch.object(voice_admin.subprocess, "Popen") as popen:
            with self.assertRaises(AdminError) as caught:
                self.admin.install_model()
        self.assertEqual(caught.exception.detail, "安装脚本不存在，请重新安装后台服务")
        popen.assert_not_called()
        with self._popen(), patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            with self.assertRaises(AdminError) as caught:
                self.admin.install_model()
        self.assertEqual(caught.exception.detail, "无法启动安装任务，请稍后重试")
        self.assertTrue(self.processes[0].killed)
        self.assertEqual((self.admin.snapshot()["installing"], self.admin.snapshot()["installError"]), (False, None))


@requires
class CliCompatibilityTests(AdminCase):
    def test_offline_pair_and_voice_json_get_what_the_menu_bar_decodes(self):
        # --pair：离线时还没有证书就生成一张（不是轮换），返回 code / fingerprint / expires，lan 由调用方补。
        offer = voice_admin.open_pairing(create_missing_cert=True)
        self.assertEqual((sorted(offer), offer["fingerprint"]), (["code", "expires", "fingerprint"], dev.cert_fingerprint()))
        self.assertTrue(dev.pairing_active())
        before = (self.voice_dir / "tls.pem").read_bytes()
        self.assertEqual(voice_admin.open_pairing(create_missing_cert=True)["fingerprint"], offer["fingerprint"])
        self.assertEqual((self.voice_dir / "tls.pem").read_bytes(), before)
        # --voice-json：菜单栏只解码 provider / installed / devices，其余字段忽略。
        snap = VoiceAdmin(DeviceManager()).snapshot()
        self.assertTrue({"provider", "installed", "devices"} <= set(snap))
        self.assertEqual((snap["provider"], snap["installed"], snap["devices"]), ("qwen", False, []))


if __name__ == "__main__":
    unittest.main()
