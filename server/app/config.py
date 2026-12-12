"""配置、配对码、token。

所有状态都在 ~/.agentdesk 下：
  config.json  端口、长期 token、手机轮询间隔（0600）
  pair.json    配对窗口（六位码 / 过期时间 / 试错次数）
"""

import json
import random
import secrets
import time
from hashlib import sha256
from pathlib import Path

HOME = Path.home()
APP_DIR = HOME / ".agentdesk"
CONFIG = APP_DIR / "config.json"
PAIR_FILE = APP_DIR / "pair.json"
STATE_DIR = APP_DIR / "state"

VERSION = "0.5.3"


def load_config():
    APP_DIR.mkdir(parents=True, exist_ok=True)
    if CONFIG.exists():
        try:
            cfg = json.loads(CONFIG.read_text())
            cfg.setdefault("pollSec", 20)
            return cfg
        except Exception:
            pass
    cfg = {"port": 8099, "token": secrets.token_hex(16)}
    CONFIG.write_text(json.dumps(cfg, indent=2))
    CONFIG.chmod(0o600)
    return cfg


def save_config(cfg):
    CONFIG.write_text(json.dumps(cfg, indent=2))
    CONFIG.chmod(0o600)


def token_fp(token):
    return sha256(token.encode()).hexdigest()[:8]


# ---------------------------------------------------------------- 配对窗口

def _read_pair():
    try:
        return json.loads(PAIR_FILE.read_text())
    except Exception:
        return {"code": None, "expires": 0, "tries": 0}


def _write_pair(d):
    APP_DIR.mkdir(parents=True, exist_ok=True)
    PAIR_FILE.write_text(json.dumps(d))
    PAIR_FILE.chmod(0o600)


def new_pair_code(ttl=300):
    code = f"{random.randint(0, 999999):06d}"
    _write_pair({"code": code, "expires": time.time() + ttl, "tries": 0})
    return code


def pair_status():
    d = _read_pair()
    code = d.get("code")
    active = bool(code) and time.time() <= d.get("expires", 0)
    return {"active": active,
            "code": code if active else None,
            "expires": int(d.get("expires", 0) * 1000),
            "tries": d.get("tries", 0)}


def clear_pair():
    d = _read_pair()
    d["code"] = None
    d["expires"] = 0
    _write_pair(d)


def redeem(code):
    d = _read_pair()
    if not d.get("code") or time.time() > d.get("expires", 0) or d.get("tries", 0) >= 5:
        return None
    if code.strip() != d["code"]:
        d["tries"] = d.get("tries", 0) + 1
        _write_pair(d)
        return None
    d["code"] = None
    _write_pair(d)
    return load_config()["token"]
