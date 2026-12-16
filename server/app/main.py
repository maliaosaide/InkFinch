"""墨雀后台。手机使用 HTTPS 8100，Mac 控制台只监听回环地址。

python -m app.main --pair            打开一次配对窗口，显示六位码与证书指纹
python -m app.main --list-devices    查看已授权设备
python -m app.main --revoke-device ID
python -m app.main --asr-provider qwen|deepseek
"""

import argparse
import json
import os
import re
import socket
import subprocess
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import mac_control, management, plugin_api, service, voice
from .board import BoardState
from .config import VERSION, VOICE_DIR, load_config, save_config
from .devices import TLS_PORT, DeviceManager, ensure_certificate, pairing_active
from .voice_admin import AdminError, VoiceAdmin, open_pairing
from .codex_reply import CodexReplyAdapter
from .replies import ReplyLedger, ReplyService

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
UDP_PORT = 9999
DISCOVER_TOKEN = b"INKFINCH?"
START_TS = time.time()
LOG_OUT = Path.home() / "Library/Logs/agentdesk.log"
LOG_ERR = Path.home() / "Library/Logs/agentdesk.err"


def _cfg_for(token: str | None):
    """只供本机菜单和浏览器使用的控制台凭据。"""
    cfg = load_config()
    if token != cfg["token"]:
        raise HTTPException(status_code=401, detail="unauthorized")
    return cfg


@asynccontextmanager
async def lifespan(local: FastAPI):
    servers = start_voice_server(local)
    threading.Thread(target=udp_responder, daemon=True).start()
    try:
        yield
    finally:
        for server in servers:
            plugin_api.stop(server)
        del local.state.management


app = FastAPI(title="InkFinch 墨雀", version=VERSION, lifespan=lifespan)
app.include_router(management.router)
app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


@app.middleware("http")
async def no_store(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Frame-Options"] = "DENY"
    return resp


@app.get("/")
def board(token: str | None = None):
    _cfg_for(token)
    return FileResponse(WEB_DIR / "index.html", media_type="text/html; charset=utf-8")


@app.get("/settings")
def settings_page(token: str | None = None):
    _cfg_for(token)
    return FileResponse(WEB_DIR / "settings.html", media_type="text/html; charset=utf-8")


@app.get("/api/board")
def api_rows(token: str | None = None):
    _cfg_for(token)
    snapshot = app.state.management.board.refresh(max_age=1)
    return JSONResponse({"revision": snapshot.revision, "rows": snapshot.local_rows(),
                         "phoneAge": voice.phone_age(), "collectError": snapshot.error})


@app.get("/api/info")
def api_info(token: str | None = None):
    cfg = _cfg_for(token)
    return {"version": VERSION, "pollSec": cfg["pollSec"]}


def _lan_addrs():
    """本机所有非回环 IPv4（换 WiFi 后地址会变，页面上要能直接看到该填哪个）。"""
    try:
        out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return []
    addrs, iface = [], ""
    for line in out.splitlines():
        m = re.match(r"^([a-z0-9]+): flags=", line)
        if m:
            iface = m.group(1)
            continue
        m = re.match(r"^\s+inet (\d+\.\d+\.\d+\.\d+)", line)
        # 只报物理网卡（en*）：bridge100/utun 那些是虚拟机/隧道地址，手机连不到。
        if m and iface.startswith("en"):
            addrs.append({"iface": iface, "ip": m.group(1)})
    return addrs


def _launchd_status():
    try:
        return service.launchd_status()
    except (OSError, subprocess.SubprocessError):
        return {"label": service.LABEL, "loaded": False, "pid": None, "lastExit": None}


def _tail(path, n=60):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 64 * 1024))
            data = f.read().decode("utf-8", "replace")
    except Exception:
        return []
    lines = data.splitlines()[-n:]
    return [re.sub(r"token=[0-9a-fA-F]{8,}", "token=<redacted>", l) for l in lines]


class ConfigBody(BaseModel):
    pollSec: int


class ServiceBody(BaseModel):
    action: str = ""


@app.post("/api/config")
def api_config(body: ConfigBody, token: str | None = None):
    cfg = _cfg_for(token)
    if not 5 <= body.pollSec <= 120:
        raise HTTPException(400, "pollSec 要在 5–120 之间")
    cfg["pollSec"] = body.pollSec
    save_config(cfg)
    return {"ok": True, "pollSec": body.pollSec}


@app.get("/server")
def server_page(token: str | None = None):
    _cfg_for(token)
    return FileResponse(WEB_DIR / "server.html", media_type="text/html; charset=utf-8")


@app.get("/api/server")
def api_server(token: str | None = None):
    return _server_info(_cfg_for(token))


def _server_info(cfg):
    return {"version": VERSION,
            "phoneAge": voice.phone_age(),
            "pid": os.getpid(),
            "startedAt": int(START_TS * 1000),
            "uptimeSec": int(time.time() - START_TS),
            "port": cfg["port"],
            "pollSec": cfg.get("pollSec", 20),
            "phonePort": TLS_PORT,
            "launchd": _launchd_status(),
            "lan": _lan_addrs()}


@app.get("/api/logs")
def api_logs(token: str | None = None):
    _cfg_for(token)
    return {"out": _tail(LOG_OUT), "err": _tail(LOG_ERR, 30),
            "outPath": str(LOG_OUT), "errPath": str(LOG_ERR)}


@app.post("/api/service")
def api_service(body: ServiceBody, token: str | None = None):
    _cfg_for(token)
    if body.action not in ("restart", "stop"):
        raise HTTPException(400, "action 只认 restart / stop")
    # 等响应发完再控制自身，菜单栏和控制台共用同一套 launchctl 参数。
    subprocess.Popen(["/bin/sh", "-c", 'sleep 1; exec "$@"', "inkfinch", *service.command(body.action)],
                     start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"ok": True, "action": body.action}


@app.get("/healthz")
def healthz():
    return PlainTextResponse("ok")


def start_voice_server(local: FastAPI | None = None):
    """三个入口共用设备、会话和账本；局域网和 Unix Socket 都不挂管理路由。"""
    ensure_certificate()
    pem = str(VOICE_DIR / "tls.pem")
    listener = socket.create_server(("0.0.0.0", TLS_PORT))
    ledger = codex = None
    try:
        ledger = ReplyLedger(VOICE_DIR / "replies.db")
        replies = ReplyService(ledger)
        codex = CodexReplyAdapter(replies)
        board = BoardState(replies, codex)
        devices = DeviceManager()
        if local is not None:
            local.state.management = management.Management(board, VoiceAdmin(devices), lambda: _server_info(load_config()))
        phone = voice.build_voice_app(devices, replies, board, voice.Transcriptions())
        config = uvicorn.Config(phone, log_level="warning", access_log=False, lifespan="off",
                                ssl_certfile=pem, ssl_keyfile=pem)
        config.load()
        server = uvicorn.Server(config)
        plugin = plugin_api.serve_plugin(replies)
    except BaseException:
        if codex:
            codex.close()
        if ledger:
            ledger.close()
        listener.close()
        raise

    def run():
        try:
            server.run(sockets=[listener])
        finally:
            codex.close()
            listener.close()

    threading.Thread(target=run, daemon=True, name="inkfinch-https").start()
    return server, plugin


def _voice_request(action, value=None):
    try:
        return mac_control.voice_request(action, value)
    except mac_control.OfflineError:
        # 保留仅安装命令行版时的离线维护。在线请求失败绝不在第二个进程里重放。
        if action == "pair":
            return {**open_pairing(create_missing_cert=True), "lan": _lan_addrs()}
        params = {"revoke": {"deviceId": value}, "provider": {"provider": value}}.get(action, {})
        return management.voice_command(VoiceAdmin(DeviceManager()), action, params)


def pair_cli(as_json=False):
    pair = _voice_request("pair")
    if as_json:
        print(json.dumps(pair))
        return
    expires = pair["expires"]
    print(f"配对码：{pair['code']}", flush=True)
    print(f"证书指纹：{pair['fingerprint']}", flush=True)
    print("5 分钟内有效。请先在手机上核对该指纹，再输入配对码。", flush=True)
    while time.time() < expires:
        if not pairing_active():
            print("配对窗口已关闭", flush=True)
            return
        time.sleep(1)
    print("配对窗口结束", flush=True)


def udp_responder():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("", UDP_PORT))
    except OSError:
        return
    print(f"UDP 发现已启动 :{UDP_PORT}", flush=True)
    while True:
        try:
            data, addr = s.recvfrom(256)
            if data.strip() == DISCOVER_TOKEN:
                s.sendto(f"INKFINCH {TLS_PORT}".encode(), addr)
        except Exception:
            time.sleep(1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--voice-json", action="store_true", help="以 JSON 返回语音设置")
    commands = ap.add_mutually_exclusive_group()
    commands.add_argument("--pair", action="store_true")
    commands.add_argument("--voice-cancel", action="store_true")
    commands.add_argument("--revoke-device", metavar="ID")
    commands.add_argument("--list-devices", action="store_true")
    commands.add_argument("--asr-provider", choices=("qwen", "deepseek"))
    commands.add_argument("--integrations", action="store_true", help="查看宿主接入与服务版本")
    commands.add_argument("--apply-integration", choices=("claude", "pi", "omp", "dsh", "codex"),
                          help="确认安装、更新或修复指定的本机接入")
    args = ap.parse_args()
    try:
        if args.integrations:
            status = mac_control.admin_request("")
            print(json.dumps({k: status[k] for k in ("release", "integrations")}, ensure_ascii=False, indent=2))
            return
        if args.apply_integration:
            host = mac_control.admin_request("/integrations/" + args.apply_integration, {})
            print(json.dumps(host, ensure_ascii=False, indent=2))
            return
        if args.pair:
            pair_cli(args.voice_json)
            return
        if args.voice_json or args.voice_cancel or args.revoke_device or args.list_devices or args.asr_provider:
            if args.voice_cancel:
                state = _voice_request("cancel")
            elif args.revoke_device:
                state = _voice_request("revoke", args.revoke_device)
            elif args.asr_provider:
                state = _voice_request("provider", args.asr_provider)
            else:
                state = _voice_request("status")
            if args.voice_json or args.voice_cancel:
                print(json.dumps(state))
            elif args.asr_provider:
                print(f"识别引擎：{state['provider']}")
            else:
                if args.revoke_device:
                    print(f"已撤销 {args.revoke_device}")
                for device in state["devices"]:
                    print(f"{device['id']}  {device['name']}  有效")
            return
    except AdminError as error:
        raise SystemExit(str(error)) from None
    except (OSError, subprocess.SubprocessError, ValueError):
        raise SystemExit("本机管理请求失败，请检查后台服务、接入配置和文件权限") from None

    port = args.port or load_config()["port"]
    print(f"{app.title} {VERSION} 本机控制台 127.0.0.1:{port}，手机 HTTPS {TLS_PORT}", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning", access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main()
