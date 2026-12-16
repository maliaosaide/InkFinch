"""只挂在 Mac 回环监听器上的管理接口。手机、旧看板链接、插件租约均无管理权限。"""

from __future__ import annotations

import hmac
import re
import threading

from fastapi import APIRouter, Depends, HTTPException, Request

from . import mac_control
from .board import BoardState
from .voice_admin import AdminError, VoiceAdmin


class Management:
    def __init__(self, board: BoardState, voice: VoiceAdmin, server_info):
        self.board = board
        self.voice = voice
        self.server_info = server_info
        self._install = threading.Lock()

    def snapshot(self):
        from . import integrations, release

        hosts = integrations.status()
        board = self.board.refresh(max_age=1)
        for host in hosts:
            host.update(board.host_counts(host["id"]))
            if host["id"] == "codex":
                host["runtime"] = self.board.codex_status()
        return {"server": dict(self.server_info(), sessionCount=len(board.rows)),
                "release": release.status(), "integrations": hosts,
                "voice": self.voice.snapshot(), "revision": board.revision, "collectError": board.error}

    def apply(self, host):
        from . import integrations

        if not self._install.acquire(blocking=False):
            raise HTTPException(409, "正在维护其他接入，请稍后再试")
        try:
            return integrations.apply(host)
        except integrations.IntegrationError as error:
            raise HTTPException(409, str(error)) from None
        except OSError:
            raise HTTPException(500, "接入维护失败，请检查安装位置和权限") from None
        finally:
            self._install.release()


def voice_command(admin: VoiceAdmin, action: str, params: dict):
    """只允许固定操作。在线管理和后台未启动时的本机 CLI 共用同一实现。"""
    if action == "status" and not params:
        return admin.snapshot()
    if action == "pair" and not params:
        return admin.pair()
    if action == "cancel" and not params:
        return admin.cancel_pair()
    if action == "revoke" and params.keys() == {"deviceId"} and isinstance(params["deviceId"], str):
        return admin.revoke(params["deviceId"])
    if action == "provider" and params.keys() == {"provider"} and params["provider"] in ("qwen", "deepseek"):
        return admin.set_provider(params["provider"])
    if action == "install" and not params:
        return admin.install_model()
    raise ValueError("未知操作或参数无效")


def _manager(request: Request) -> Management:
    # 不使用 URL 中的旧看板 token。浏览器请求还必须来自同一回环来源。
    host = request.headers.get("host", "")
    origin = request.headers.get("origin")
    if (not request.client or request.client.host not in ("127.0.0.1", "::1")
            or not re.fullmatch(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?", host)
            or origin not in (None, "http://" + host)
            or request.headers.get("sec-fetch-site") not in (None, "same-origin", "none")):
        raise HTTPException(403, "仅允许 Mac 本机管理")
    auth = request.headers.get("authorization", "")
    if not auth.isascii() or not hmac.compare_digest(auth, "Bearer " + mac_control.management_token()):
        raise HTTPException(401, "需要本机管理授权")
    return request.app.state.management


async def _confirmed(request: Request):
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "需要 JSON 请求")
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "请求格式无效") from None
    if not isinstance(body, dict) or body.pop("confirm", None) is not True:
        raise HTTPException(400, "请先在 Mac 上确认操作")
    return body


router = APIRouter(prefix="/api/manage", include_in_schema=False)


@router.get("")
def status(manager: Management = Depends(_manager)):
    return manager.snapshot()


@router.get("/voice")
def voice_status(manager: Management = Depends(_manager)):
    return manager.voice.snapshot()


@router.post("/voice/{action}")
def voice_operation(action: str, manager: Management = Depends(_manager), params: dict = Depends(_confirmed)):
    if action == "status":
        raise HTTPException(400, "请使用只读查询")
    try:
        result = voice_command(manager.voice, action, params)
    except AdminError as error:
        raise HTTPException(error.status, error.detail) from None
    except ValueError:
        raise HTTPException(400, "未知操作或参数无效") from None
    except OSError:
        raise HTTPException(500, "请检查语音设置目录与权限") from None
    if action == "provider":
        manager.board.notify()
    if action == "pair":
        result["lan"] = manager.server_info()["lan"]
    return result


@router.post("/integrations/{host}")
def apply_integration(host: str, manager: Management = Depends(_manager), params: dict = Depends(_confirmed)):
    if params or host not in ("claude", "pi", "omp", "dsh", "codex", "vscode"):
        raise HTTPException(400, "不支持的接入或参数")
    return manager.apply(host)
