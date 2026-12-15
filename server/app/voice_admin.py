"""本机操作者的管理入口：配对窗口、已授权设备、识别引擎与本机模型安装。

菜单栏 CLI 与回环控制台共用这一层。VoiceAdmin 与手机端共用同一个 DeviceManager，
撤销对运行中的会话立即生效。状态仍由 config / devices 模块落在 ~/.agentdesk/voice，
这里只做编排和并发控制：

- 配对只读取正在使用的证书算指纹，绝不轮换（轮换只发生在服务启动时）。
- 管理动作串行；开窗、关窗和撤销与手机端的 pair 共用 DeviceManager 的锁。
- 安装只在后台运行固定的 scripts/setup-asr.sh --download，没有任何其他参数；只有操作者在 Mac 上
  确认下载后才会走到这里。同一时刻只有一个任务，脚本输出不保存、不打日志，错误路径不打印任何内容。

错误统一抛 AdminError：status 给 HTTP 用，detail 是可以直接给操作者看的中文，
不带路径、密钥、配对码或脚本原始输出。本层不读钥匙串，也不接收任何路径参数。
"""

from __future__ import annotations

import os
import signal
import subprocess
import threading
from contextlib import contextmanager, nullcontext
from importlib.util import find_spec
from pathlib import Path

from . import asr, config, devices

INSTALL_TIMEOUT_SEC = 45 * 60
SETUP_SCRIPT = "setup-asr.sh"
# 安装脚本只需要这些环境变量：服务器环境里的密钥不会传给子进程。
INSTALL_ENV = ("HOME", "PATH", "LANG", "LC_ALL", "TMPDIR")

_INSTALL_FAILED = "本机识别安装失败，请在终端运行 setup-asr.sh --download 查看完整输出"
_INSTALL_TIMED_OUT = "安装超时已中止，请在终端运行 setup-asr.sh --download 查看原因"
# 脚本自己打印的固定原因 -> 给操作者的提示。只认这些文案，绝不回显脚本原始输出（里面带本机路径）。
_INSTALL_FAILURES = (
    ("指定的模型目录不存在", "INKFINCH_ASR_MODEL 指定的模型目录不存在，请检查后重试"),
    ("模型文件校验失败", "模型文件校验失败，下载或本机副本不完整，请重新安装"),
    ("本机识别需要 Apple Silicon", "本机识别需要 Apple Silicon，仍可使用 DeepSeek 云端识别"),
    ("请先安装墨雀后台服务", "后台服务安装不完整，请重新运行 install-server.sh"),
    ("找不到 requirements-asr.txt", "后台服务安装不完整，请重新运行 install-server.sh"),
    ("模型自检失败", "模型自检失败，请在终端运行 setup-asr.sh --download 查看完整输出"),
    ("curl:", "模型下载失败，请检查网络后重试"),
    ("ERROR:", "识别依赖安装失败，请在终端运行 setup-asr.sh --download 查看完整输出"),
)


class AdminError(Exception):
    """status 用于 HTTP 响应，detail 是给本机操作者看的简短中文。"""

    def __init__(self, detail: str, status: int = 400):
        super().__init__(detail)
        self.detail = detail
        self.status = status


@contextmanager
def _disk_errors(save_message: str):
    """语音目录属主或权限不对时拒绝使用，不自动修正已有运行目录（与 config.voice_dir 一致）。"""
    try:
        yield
    except PermissionError:
        raise AdminError("语音回复目录必须仅当前用户可访问", 500) from None
    except OSError:
        raise AdminError(save_message, 500) from None


def current_fingerprint(create_missing: bool = False) -> str:
    """正在使用的证书指纹：只读磁盘上的 tls.pem，绝不轮换。

    服务运行中换了证书，手机核对并固定住的指纹就对不上。create_missing 只在还没有证书时
    生成一张（离线 --pair 第一次用），已有文件时同样只读。
    """
    path = config.voice_file("tls.pem")
    try:
        pem = path.read_bytes() if path.exists() else b""
    except OSError:
        pem = b""
    if not pem:
        if not create_missing:
            raise AdminError("证书尚未就绪，请重启后台服务后再试", 503)
        with _disk_errors("证书无法生成，请重启后台服务"):
            pem = devices.ensure_certificate()
    try:
        return devices.cert_fingerprint(pem)
    except (ValueError, TypeError, AttributeError):
        raise AdminError("证书无法读取，请重启后台服务", 503) from None


def open_pairing(create_missing_cert: bool = False) -> dict:
    """开启限时窗口并返回 {code, fingerprint, expires}（Unix 秒）。先取指纹再开窗：取不到就不留窗口。"""
    fingerprint = current_fingerprint(create_missing_cert)
    with _disk_errors("无法保存配对状态，请稍后重试"):
        code, expires = devices.open_pair_window()
    return {"code": code, "fingerprint": fingerprint, "expires": int(expires)}


def _mlx_installed() -> bool:
    try:
        return find_spec("mlx_audio") is not None
    except (ImportError, ValueError):
        return False


def _local_model_ready() -> bool:
    """与识别时同一个判定：模型目录里有 model.safetensors，且 mlx_audio 能导入。"""
    try:
        asr._model_dir()
    except RuntimeError:
        return False
    return _mlx_installed()


def _setup_script() -> Path | None:
    """位置固定：安装后的运行目录 scripts/setup-asr.sh，或仓库里的 scripts/setup-asr.sh。"""
    here = Path(__file__).resolve().parent
    for candidate in (here.parent / "scripts" / SETUP_SCRIPT, here.parent.parent / "scripts" / SETUP_SCRIPT):
        if candidate.is_file():
            return candidate
    return None


def _install_env() -> dict:
    env = {name: os.environ[name] for name in INSTALL_ENV if os.environ.get(name)}
    env.setdefault("HOME", str(Path.home()))
    env.setdefault("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    model = os.environ.get("INKFINCH_ASR_MODEL", "")
    if os.path.isabs(model):
        env["INKFINCH_ASR_MODEL"] = model    # 脚本按既定顺序复用本机模型；相对路径与本机判定一样不认
    return env


def _install_error(output: str) -> str:
    for needle, message in _INSTALL_FAILURES:
        if needle in output:
            return message
    return _INSTALL_FAILED


def _kill_group(process):
    """脚本自己成组（start_new_session）：连同它起的 pip、自检进程一起结束。"""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except OSError:
        pass


class VoiceAdmin:
    """本机操作者的管理入口。devices 必须是手机端正在用的那个 DeviceManager。"""

    def __init__(self, devices: devices.DeviceManager):
        self._devices = devices
        self._lock = threading.RLock()       # 管理动作串行；安装任务只在起止时短暂持有
        self._installing = False
        self._install_error = None

    def snapshot(self) -> dict:
        """当前状态。除安装进度外都是磁盘上的即时值，每次重新读取。"""
        with self._lock:
            installing, install_error = self._installing, self._install_error
        try:
            fingerprint = current_fingerprint()
        except AdminError:
            fingerprint = None
        return {"provider": config.asr_provider(),
                "installed": _local_model_ready(),
                "devices": [{"id": d["id"], "name": d["name"], "createdAt": d.get("createdAt", 0)}
                            for d in self._devices.list_devices() if not d["revoked"]],
                "installing": installing,
                "installError": install_error,
                "pairing": devices.pairing_active(),
                "fingerprint": fingerprint}

    def pair(self) -> dict:
        """开启限时窗口，返回 {code, fingerprint, expires}。与手机端 pair、撤销共用 DeviceManager 的锁。"""
        with self._lock, self._device_lock():
            return open_pairing()

    def cancel_pair(self) -> dict:
        with self._lock, self._device_lock(), _disk_errors("无法保存配对状态，请稍后重试"):
            devices.close_pair_window()
        return self.snapshot()

    def revoke(self, device_id: str) -> dict:
        """撤销后旧会话立即失效。在 DeviceManager 的锁内完成，手机端正在进行的 pair 不会绕过这次撤销。"""
        if not isinstance(device_id, str) or not device_id:
            raise AdminError("设备标识无效")
        with self._lock, self._device_lock(), _disk_errors("无法保存设备登记，请稍后重试"):
            if not self._devices.revoke(device_id):
                raise AdminError("设备不存在或已撤销", 404)
        return self.snapshot()

    def set_provider(self, provider: str) -> dict:
        """只改本机选择。DeepSeek 的密钥由本机环境或钥匙串提供，不经过这里。"""
        if provider not in asr.PROVIDERS:
            raise AdminError("识别引擎只认 qwen / deepseek")
        with self._lock, _disk_errors("无法保存识别设置，请稍后重试"):
            config.set_asr_provider(provider)
        return self.snapshot()

    def install_model(self) -> dict:
        """后台运行固定的 scripts/setup-asr.sh --download，没有任何其他参数。

        下载约 2.5 GB，只有操作者在 Mac 上确认后才会调用。立即返回，进度看 snapshot() 的
        installing / installError。同一时刻只有一个任务。
        """
        script = _setup_script()
        if script is None:
            raise AdminError("安装脚本不存在，请重新安装后台服务", 500)
        with self._lock:
            if self._installing:
                raise AdminError("本机模型正在安装，请等待完成", 409)
            try:
                process = subprocess.Popen(["/bin/bash", str(script), "--download"], stdin=subprocess.DEVNULL,
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                           errors="replace", env=_install_env(), start_new_session=True)
            except OSError:
                raise AdminError("无法启动安装脚本，请重新安装后台服务", 500) from None
            self._installing, self._install_error = True, None
            try:
                threading.Thread(target=self._await_install, args=(process,), daemon=True,
                                 name="inkfinch-asr-install").start()
            except RuntimeError:              # 起不了线程：不能让守卫永远停在「安装中」
                process.kill()
                self._installing = False
                raise AdminError("无法启动安装任务，请稍后重试", 500) from None
        return self.snapshot()

    def _await_install(self, process):
        """后台线程：等脚本结束，只把结论写回状态。脚本输出只用来判断原因，不保存、不打日志。"""
        error = _INSTALL_FAILED
        try:
            try:
                out, err = process.communicate(timeout=INSTALL_TIMEOUT_SEC)
            except subprocess.TimeoutExpired:
                _kill_group(process)
                process.communicate()
                error = _INSTALL_TIMED_OUT
            else:
                error = _install_error(out + err) if process.returncode else None
        except Exception:
            pass            # 意外也只落成上面的固定提示：不让线程默认的异常输出把任何内容打进日志
        finally:
            with self._lock:
                self._installing, self._install_error = False, error

    def _device_lock(self):
        """DeviceManager 内部的可重入锁；对象上没有时退化为只靠管理锁。"""
        return getattr(self._devices, "_lock", None) or nullcontext()
