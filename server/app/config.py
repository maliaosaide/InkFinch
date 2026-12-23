"""本机看板配置、设备登记和语音识别设置。

config.json 的 token 仅供 Mac 本机使用。手机通过私有目录 voice/ 下的
证书和设备公钥完成配对与认证。
"""

import json
import os
import secrets
import stat
from pathlib import Path

HOME = Path.home()
APP_DIR = HOME / ".agentdesk"
CONFIG = APP_DIR / "config.json"
STATE_DIR = APP_DIR / "state"
VOICE_DIR = APP_DIR / "voice"

VERSION = "0.9.4"


def load_config():
    APP_DIR.mkdir(parents=True, exist_ok=True)
    if CONFIG.exists():
        try:
            cfg = json.loads(CONFIG.read_text())
            cfg.setdefault("pollSec", 20)
            return cfg
        except Exception:
            pass
    cfg = {"port": 8099, "token": secrets.token_hex(16), "pollSec": 20}
    save_config(cfg)
    return cfg


def save_config(cfg):
    _atomic_json(CONFIG, cfg)


# ---------------------------------------------------------------- 语音回复

def voice_dir(create=False):
    """语音回复的私有目录。属主或权限不对时拒绝使用，不自动修正已有运行目录。"""
    folder = VOICE_DIR
    if create:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("语音回复目录必须仅当前用户可访问")
    return folder


def voice_file(name):
    return VOICE_DIR / name


def asr_provider():
    """本机选择的识别引擎。文件缺失或内容不合法时回退到 qwen。"""
    path = voice_file("provider")
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        return "qwen"
    return value if value in ("qwen", "deepseek") else "qwen"


def set_asr_provider(provider):
    if provider not in ("qwen", "deepseek"):
        raise ValueError("识别引擎只认 qwen / deepseek")
    folder = voice_dir(create=True)
    path = folder / "provider"
    temp = folder / f"provider.{secrets.token_hex(8)}"
    try:
        temp.write_text(provider, encoding="utf-8")
        temp.chmod(0o600)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    return provider


# ---------------------------------------------------------------- 设备登记

def _atomic_json(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{secrets.token_hex(6)}")
    try:
        temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        temp.chmod(0o600)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def load_devices():
    path = voice_file("devices.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and isinstance(data.get("devices"), dict) else {"devices": {}}
    except OSError:
        return {"devices": {}}


def save_devices(data):
    _atomic_json(voice_file("devices.json"), data)
