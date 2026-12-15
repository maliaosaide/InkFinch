"""手机统一的 HTTPS 入口。看板、通知、转写和回复共用设备授权。"""

from __future__ import annotations

import asyncio
import io
import json
import re
import threading
import time
import wave

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError

from .board import BoardState
from .config import VERSION, asr_provider, load_config
from .replies import ReplyError, ReplyService

MAX_AUDIO_BYTES = 2_100_000    # 60 秒 16 kHz 单声道 16 位约 1.92 MB，留出头部的余量
MAX_AUDIO_SEC = 60
PROVIDERS = ("qwen", "deepseek")
_last_phone = None
_CAPTURE_ID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def phone_age():
    """距上一次通过设备鉴权的看板请求的秒数，供 Mac 菜单栏显示。"""
    return None if _last_phone is None else int(time.monotonic() - _last_phone)


class PairBody(BaseModel):
    code: str = Field(min_length=4, max_length=8)
    publicKey: str = Field(min_length=32, max_length=512)


class ChallengeBody(BaseModel):
    deviceId: str = Field(min_length=4, max_length=64)


class AuthBody(BaseModel):
    deviceId: str = Field(min_length=4, max_length=64)
    signature: str = Field(min_length=8, max_length=512)


class ReplyBody(BaseModel):
    conversationKey: str = Field(min_length=16, max_length=64)
    replyRef: str = Field(min_length=8, max_length=64)
    turnRevision: str = Field(min_length=1, max_length=200)
    messageId: str = Field(min_length=36, max_length=36)
    text: str = Field(min_length=1, max_length=20_000)


def _error(status: int, detail: str):
    return JSONResponse({"detail": detail}, status_code=status)


def _bearer(request: Request):
    header = request.headers.get("authorization") or ""
    scheme, _, token = header.partition(" ")
    return token if scheme.lower() == "bearer" and token else None


class Transcriptions:
    """每个录音一个任务。同一时刻只跑一个识别，取消或断线即释放。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._tasks = {}        # captureId -> (deviceId, asyncio.Task)

    def start(self, capture_id, device_id, audio, provider, loop, transcribe, gate):
        with self._lock:
            if capture_id in self._tasks:
                return None
            task = loop.create_task(self._run(audio, provider, transcribe, gate))
            self._tasks[capture_id] = (device_id, task)
            return task

    @staticmethod
    async def _run(audio, provider, transcribe, gate):
        async with gate:
            return await transcribe(audio, provider)

    def cancel(self, capture_id, device_id):
        """只允许创建它的设备取消。别的设备不能终止或移除这条任务。"""
        with self._lock:
            entry = self._tasks.get(capture_id)
            if not entry or entry[0] != device_id:
                return False
            del self._tasks[capture_id]
        entry[1].cancel()
        return True

    def finish(self, capture_id, device_id):
        with self._lock:
            entry = self._tasks.get(capture_id)
            if entry and entry[0] == device_id:
                del self._tasks[capture_id]


def validate_wav(audio: bytes):
    """检查 WAV 头、采样格式与时长。返回 None 或抛 ReplyError。"""
    try:
        with wave.open(io.BytesIO(audio), "rb") as stream:
            channels, width, rate, frames = (stream.getnchannels(), stream.getsampwidth(),
                                             stream.getframerate(), stream.getnframes())
    except (wave.Error, EOFError, ValueError):
        raise ReplyError("录音格式无法识别，请重新录制", 422) from None
    if channels != 1 or width != 2 or rate != 16000:
        raise ReplyError("录音需要 16 kHz、单声道、16 位", 422)
    if frames == 0:
        raise ReplyError("录音为空，请重新录制", 422)
    if frames > rate * MAX_AUDIO_SEC:
        raise ReplyError("录音超过 60 秒上限", 422)


def build_voice_app(devices, replies: ReplyService, board: BoardState, transcriptions: Transcriptions):
    from .devices import AuthError

    app = FastAPI(title="InkFinch 手机端", version=VERSION, docs_url=None, openapi_url=None, redoc_url=None)
    gate = None

    @app.exception_handler(AuthError)
    async def auth_error(_request: Request, error: AuthError):
        return _error(error.status, error.detail)

    @app.exception_handler(ReplyError)
    async def reply_error(_request: Request, error: ReplyError):
        return _error(error.status, error.detail)

    @app.exception_handler(ValidationError)
    async def validation_error(_request: Request, error: ValidationError):
        # 不回传 pydantic 的字段细节，只给出稳定的短提示。
        return _error(422, "请求字段无效")

    def _device(request: Request):
        return devices.authenticate(_bearer(request))

    @app.get("/v1/healthz")
    async def healthz():
        return {"ok": True, "version": VERSION}

    @app.post("/v1/pair")
    async def pair(body: PairBody):
        return {"deviceId": devices.pair(body.code, body.publicKey)}

    @app.post("/v1/challenge")
    async def challenge(body: ChallengeBody):
        return {"challenge": devices.challenge(body.deviceId)}

    @app.post("/v1/auth")
    async def auth(body: AuthBody):
        token, ttl = devices.auth(body.deviceId, body.signature)
        return {"token": token, "expiresIn": ttl}

    @app.get("/v1/board")
    async def read_board(request: Request, after: str | None = None):
        global _last_phone
        bearer = _bearer(request)
        devices.authenticate(bearer)
        _last_phone = time.monotonic()
        snapshot = await board.rows_after(after)
        # 长轮询最长会等数秒，期间设备可能已被撤销：交付前再核对一次。
        devices.authenticate(bearer)
        if snapshot is None:
            return Response(status_code=204)
        return {"revision": snapshot.revision, "rows": snapshot.rows, "provider": snapshot.provider,
                "serverTime": int(time.time() * 1000), "pollSec": load_config().get("pollSec", 20),
                "collectError": snapshot.error}

    @app.post("/v1/transcriptions")
    async def transcribe(request: Request):
        nonlocal gate
        bearer = _bearer(request)
        device = devices.authenticate(bearer)
        capture_id = (request.headers.get("x-capture-id") or "").lower()
        if not _CAPTURE_ID.fullmatch(capture_id):
            raise ReplyError("录音标识无效", 422)
        provider = request.headers.get("x-asr-provider") or ""
        if provider not in PROVIDERS:
            raise ReplyError("识别引擎参数无效", 422)
        if provider != asr_provider():
            raise ReplyError("识别引擎与本机设置不一致", 409)
        audio = await request.body()
        if not audio or len(audio) > MAX_AUDIO_BYTES:
            raise ReplyError("录音大小不合适", 413)
        validate_wav(audio)
        from . import asr   # 延迟导入：没有识别依赖时其余接口照常可用
        if gate is None:
            gate = asyncio.Semaphore(1)
        task = transcriptions.start(capture_id, device["id"], audio, provider,
                                    asyncio.get_running_loop(), asr.transcribe, gate)
        if task is None:
            raise ReplyError("这条录音已在处理", 409)
        try:
            text = await asyncio.shield(task)
        except asyncio.CancelledError:
            task.cancel()
            raise
        except ValueError as error:
            raise ReplyError(str(error) or "录音无法识别", 422) from None
        except RuntimeError as error:
            raise ReplyError(str(error) or "识别失败，请稍后重试", 503) from None
        except Exception:
            raise ReplyError("识别失败，请稍后重试", 503) from None
        finally:
            transcriptions.finish(capture_id, device["id"])
        # 识别可能跑了很久，期间设备可能已被撤销：文字不交给它。
        devices.authenticate(bearer)
        if not text or not text.strip():
            raise ReplyError("没有识别到文字，请重新录制", 422)
        return {"captureId": capture_id, "text": text.strip()}

    @app.delete("/v1/transcriptions/{capture_id}")
    async def cancel_transcription(capture_id: str, request: Request):
        device = _device(request)
        if not _CAPTURE_ID.fullmatch(capture_id):
            raise ReplyError("录音标识无效", 422)
        transcriptions.cancel(capture_id.lower(), device["id"])
        return {"ok": True}

    @app.post("/v1/replies")
    async def submit_reply(request: Request):
        # 先鉴权再解析请求体：未授权的调用者不能借校验错误探明字段格式。
        device = _device(request)
        body = ReplyBody(**await _json_object(request))
        return replies.submit(device["id"], body.model_dump())

    @app.get("/v1/replies/{message_id}")
    async def reply_status(message_id: str, request: Request):
        device = _device(request)
        return replies.status(device["id"], message_id)

    return app


async def _json_object(request: Request):
    try:
        data = json.loads(await request.body())
    except ValueError:
        raise ReplyError("请求内容不是有效的 JSON", 400) from None
    if not isinstance(data, dict):
        raise ReplyError("请求内容必须是 JSON 对象", 400)
    return data
