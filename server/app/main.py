"""InkFinch 墨雀 后端（FastAPI）。

一个进程干三件事：采集（collect.py）、给手机/AI 的 JSON 接口、配对与静态前端。
启动：  python -m app.main            # uvicorn，默认 8099
配对：  python -m app.main --pair     # 打印六位码并等手机来换 token
"""

import argparse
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

from .collect import scan
from .config import (VERSION, clear_pair, load_config, new_pair_code, pair_status,
                     redeem, save_config, token_fp)

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
UDP_PORT = 9999
DISCOVER_TOKEN = b"AGENTDESK?"
LABEL = "com.agentdesk.server"
START_TS = time.time()
LOG_OUT = Path.home() / "Library/Logs/agentdesk.log"
LOG_ERR = Path.home() / "Library/Logs/agentdesk.err"


APP_UA = "AgentDeskApp"


def _is_app(request: Request) -> bool:
    """手机 App 是 WebView，用自定义 UA 标记自己；控制台只给 Mac 浏览器用。"""
    return APP_UA in (request.headers.get("user-agent") or "")


def _desktop_only(request: Request):
    if _is_app(request):
        raise HTTPException(403, "服务端控制台只能在 Mac 上打开")


def _cfg_for(token: str | None):
    """除静态资源和 /pair 外，所有请求都要带正确的 token。"""
    cfg = load_config()
    if token != cfg["token"]:
        raise HTTPException(status_code=401, detail="unauthorized")
    return cfg


@asynccontextmanager
async def lifespan(_app: FastAPI):
    cfg = load_config()
    threading.Thread(target=udp_responder, args=(cfg["port"],), daemon=True).start()
    yield


app = FastAPI(title="InkFinch 墨雀", version=VERSION, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


@app.middleware("http")
async def no_store(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/")
def board(token: str | None = None):
    _cfg_for(token)
    return FileResponse(WEB_DIR / "index.html", media_type="text/html; charset=utf-8")


@app.get("/settings")
def settings_page(token: str | None = None):
    _cfg_for(token)
    return FileResponse(WEB_DIR / "settings.html", media_type="text/html; charset=utf-8")


@app.get("/api.json")
def api_rows(token: str | None = None):
    cfg = _cfg_for(token)
    return JSONResponse({"rows": scan(),
                         "serverTime": int(time.time() * 1000),
                         "pollSec": cfg.get("pollSec", 20)})


@app.get("/api/info")
def api_info(token: str | None = None):
    cfg = _cfg_for(token)
    return {"version": VERSION,
            "pollSec": cfg.get("pollSec", 20),
            "tokenFp": token_fp(cfg["token"]),
            "pair": pair_status(),
            "serverTime": int(time.time() * 1000)}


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
        out = subprocess.run(["launchctl", "list"], capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return {"label": LABEL, "loaded": False, "pid": None, "lastExit": None}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[2] == LABEL:
            pid = parts[0]
            return {"label": LABEL, "loaded": True,
                    "pid": int(pid) if pid.isdigit() else None, "lastExit": parts[1]}
    return {"label": LABEL, "loaded": False, "pid": None, "lastExit": None}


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


class PairBody(BaseModel):
    action: str = ""


class ConfigBody(BaseModel):
    pollSec: int


class CodeBody(BaseModel):
    code: str = ""


class ServiceBody(BaseModel):
    action: str = ""


@app.post("/api/pair")
def api_pair(body: PairBody, token: str | None = None):
    _cfg_for(token)
    if body.action == "start":
        new_pair_code()
    elif body.action == "cancel":
        clear_pair()
    else:
        raise HTTPException(400, "action 只认 start / cancel")
    return {"ok": True, "pair": pair_status()}


@app.post("/api/config")
def api_config(body: ConfigBody, token: str | None = None):
    cfg = _cfg_for(token)
    if not 5 <= body.pollSec <= 120:
        raise HTTPException(400, "pollSec 要在 5–120 之间")
    cfg["pollSec"] = body.pollSec
    save_config(cfg)
    return {"ok": True, "pollSec": body.pollSec}


@app.post("/pair")
def api_redeem(body: CodeBody):
    tok = redeem(body.code)
    if not tok:
        raise HTTPException(403, "码不对或已过期")
    return {"ok": True, "token": tok}


@app.get("/server")
def server_page(request: Request, token: str | None = None):
    _cfg_for(token)
    _desktop_only(request)
    return FileResponse(WEB_DIR / "server.html", media_type="text/html; charset=utf-8")


@app.get("/api/server")
def api_server(request: Request, token: str | None = None):
    cfg = _cfg_for(token)
    _desktop_only(request)
    return {"version": VERSION,
            "pid": os.getpid(),
            "startedAt": int(START_TS * 1000),
            "uptimeSec": int(time.time() - START_TS),
            "port": cfg["port"],
            "pollSec": cfg.get("pollSec", 20),
            "tokenFp": token_fp(cfg["token"]),
            "launchd": _launchd_status(),
            "lan": _lan_addrs()}


@app.get("/api/logs")
def api_logs(request: Request, token: str | None = None):
    _cfg_for(token)
    _desktop_only(request)
    return {"out": _tail(LOG_OUT), "err": _tail(LOG_ERR, 30),
            "outPath": str(LOG_OUT), "errPath": str(LOG_ERR)}


@app.post("/api/service")
def api_service(body: ServiceBody, request: Request, token: str | None = None):
    _cfg_for(token)
    _desktop_only(request)
    if body.action not in ("restart", "stop"):
        raise HTTPException(400, "action 只认 restart / stop")
    uid = os.getuid()
    if body.action == "restart":
        cmd = f"sleep 1; launchctl kickstart -k gui/{uid}/{LABEL}"
    else:
        cmd = f"sleep 1; launchctl bootout gui/{uid}/{LABEL}"
    # 用新会话把命令甩出去：服务自己马上会被杀，命令不能跟着一起死。
    subprocess.Popen(["/bin/sh", "-c", cmd], start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"ok": True, "action": body.action}


@app.get("/healthz")
def healthz():
    return PlainTextResponse("ok")


def udp_responder(port):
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
            print(f"UDP 发现来自 {addr[0]}:{addr[1]} {data[:32]!r}", flush=True)
            if data.strip() == DISCOVER_TOKEN:
                cfg = load_config()
                s.sendto(f"AGENTDESK {addr[0]} {cfg['port']}".encode(), addr)
        except Exception:
            time.sleep(1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--pair", action="store_true")
    args = ap.parse_args()
    cfg = load_config()

    if args.pair:
        code = new_pair_code()
        print(f"配对码：{code}", flush=True)
        print(f"5 分钟内有效。手机端填服务器地址 http://<这台机器的 IP>:{cfg['port']}", flush=True)
        while time.time() < pair_status()["expires"] / 1000 and pair_status()["active"]:
            time.sleep(1)
        print("配对窗口结束", flush=True)
        return

    port = args.port or cfg["port"]
    print(f"{app.title} {VERSION} 已启动: http://0.0.0.0:{port}/", flush=True)
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning")


if __name__ == "__main__":
    main()
