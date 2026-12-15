"""本机插件的 HTTP over AF_UNIX 入口。

套接字在 ~/.agentdesk/reply/reply.sock，目录 0700、仅当前用户。这个监听器只挂在
Unix 套接字上，手机接口和本机控制台都不暴露这些路由。
"""

from __future__ import annotations

import os
import json
import socket
import stat
import threading
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .config import APP_DIR
from .replies import ReplyError, ReplyService

SOCKET_NAME = "reply.sock"
SOCKET_DIR = APP_DIR / "reply"


def socket_path():
    return SOCKET_DIR / SOCKET_NAME


def build_plugin_app(service: ReplyService):
    app = FastAPI(docs_url=None, openapi_url=None, redoc_url=None)

    @app.exception_handler(ReplyError)
    async def reply_error(_request: Request, error: ReplyError):
        return JSONResponse({"detail": error.detail}, status_code=error.status)

    async def body(request: Request):
        try:
            data = json.loads(await request.body())
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise ReplyError("请求内容必须是 JSON 对象", 400)
        return data

    @app.post("/register")
    async def register(request: Request):
        return service.register(await body(request))

    @app.post("/unregister")
    async def unregister(request: Request):
        return service.unregister(await body(request))

    @app.post("/renew")
    async def renew(request: Request):
        return service.renew(await body(request))

    @app.post("/poll")
    async def poll(request: Request):
        return service.poll(await body(request))

    @app.post("/ack")
    async def ack(request: Request):
        return service.ack(await body(request))

    @app.post("/report")
    async def report(request: Request):
        return service.report(await body(request))

    return app


def _bind_socket(path: Path):
    """先建套接字再交给 uvicorn，保证路径权限在监听前就已正确。

    路径上已有东西时只移除确认无进程监听的旧套接字；普通文件或仍在服务的套接字都不碰。
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("插件目录必须仅当前用户可访问")
    if path.exists() or path.is_symlink():
        info = path.lstat()
        if not stat.S_ISSOCK(info.st_mode):
            raise FileExistsError(f"{path} 不是套接字，未覆盖")
        if _is_serving(path):
            raise FileExistsError(f"{path} 已有服务在监听")
        path.unlink()
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server.bind(str(path))
    except OSError:
        server.close()
        raise
    os.chmod(path, 0o600)
    server.listen(64)
    return server


def _is_serving(path: Path):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.5)
            probe.connect(str(path))
        return True
    except OSError:
        return False


def serve_plugin(service: ReplyService):
    """在后台线程里运行本机插件监听器。返回 uvicorn.Server，置 should_exit 即可停止。"""
    path = socket_path()
    app = build_plugin_app(service)
    server = _bind_socket(path)
    config = uvicorn.Config(app, log_level="warning", access_log=False, lifespan="off")
    server_instance = uvicorn.Server(config)
    server_instance.servers = [server]
    threading.Thread(target=_serve, args=(server_instance, path), daemon=True, name="inkfinch-plugin").start()
    return server_instance


def _serve(server: uvicorn.Server, path: Path):
    try:
        server.run(sockets=[server.servers[0]])
    finally:
        path.unlink(missing_ok=True)


def stop(server: uvicorn.Server):
    """请求 uvicorn.Server 退出。新版本的 should_exit 是布尔值，旧版本是 Event。"""
    exit_flag = server.should_exit
    if hasattr(exit_flag, "set"):
        exit_flag.set()
    else:
        server.should_exit = True

