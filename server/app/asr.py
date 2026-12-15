"""语音识别：本机 Qwen3-ASR（默认）与用户显式选择的 DeepSeek。

只暴露一个入口：
    async transcribe(audio: bytes, provider: str) -> str

audio 是已通过 voice.validate_wav 检查的 16 kHz 单声道 PCM16 WAV，音频只留在内存。
失败时抛 ValueError（用户可恢复，如静音、未配置密钥）或 RuntimeError（本机或服务暂时不可用），
错误文案都是可以直接给用户看的中文，不带路径、密钥或上游原始响应。

本机模型在一个常驻的专用线程里串行识别，不占用 FastAPI 事件循环；请求方取消时
正在跑的推理会在后台跑完并被丢弃。只用 DeepSeek 的机器不需要安装 MLX 与 numpy。
本地失败绝不转到云端：云端只能由本机设置显式开启。
"""

from __future__ import annotations

import asyncio
import io
import os
import struct
import subprocess
import sys
import wave
from array import array
from concurrent.futures import ThreadPoolExecutor

from .config import asr_provider

PROVIDERS = ("qwen", "deepseek")

DEFAULT_MODEL_DIR = os.path.expanduser("~/.local/share/inkfinch/models/Qwen3-ASR-1.7B-8bit")
DEEPSEEK_URL = "https://api.deepseek.com/v1/tools/asr"
DEEPSEEK_TIMEOUT_SEC = 120
DEEPSEEK_KEYCHAIN_SERVICE = "InkFinch.DeepSeek"

# 模型对没有语音的输入也会编出文字（纯静音时会把下面的热词表原样念出来），所以先看能量。
# 只拦接近数字静音的录音：正常手机说话约 -30 dBFS，真实语音衰减 20 dB 后约 -39 dBFS。
SILENCE_RMS = 10 ** (-65 / 20)    # -65 dBFS
SILENCE_PEAK = 4                  # 采样点绝对值的上限（LSB）；直流或单点毛刺不算语音
HOTWORDS = ("FastAPI", "Codex", "Claude Code", "Android", "InkFinch", "DSH")


class _LocalEngine:
    """常驻的 Qwen3-ASR。模型在第一次识别时加载，之后一直留在内存里。

    所有调用都来自下方唯一的单线程执行器，这里不需要再加锁。
    """

    def __init__(self):
        self._model = None

    def transcribe(self, raw):
        if self._model is None:
            self._model = _load_model()
        return self._model(raw)


_engine = _LocalEngine()
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="inkfinch-asr")


def _model_dir():
    path = os.environ.get("INKFINCH_ASR_MODEL") or DEFAULT_MODEL_DIR
    if not os.path.isabs(path):
        raise RuntimeError("识别模型路径配置无效")
    if not os.path.isfile(os.path.join(path, "model.safetensors")):
        raise RuntimeError("本机识别模型未安装，请先运行 scripts/setup-asr.sh")
    return path


def _load_model():
    path = _model_dir()
    try:
        import numpy as np
        from mlx_audio.stt import load
    except ImportError as error:
        raise RuntimeError(f"本机识别依赖未安装：{error.name}") from None
    try:
        # 传入的是已有的绝对目录，mlx-audio 直接读本地文件，不会触发下载。
        model = load(path)
    except Exception:
        raise RuntimeError("本机识别模型加载失败，请重新运行 scripts/setup-asr.sh") from None

    def generate(samples):
        audio = np.frombuffer(samples, dtype="<i2").astype(np.float32) / 32768.0
        return model.generate(audio, language="Chinese", verbose=False, hotwords=list(HOTWORDS)).text

    return generate


def _pcm(audio: bytes):
    """WAV 字节 -> 小端 int16 采样。调用方已经用 validate_wav 校验过格式。"""
    try:
        with wave.open(io.BytesIO(audio), "rb") as stream:
            return stream.readframes(stream.getnframes())
    except (OSError, EOFError, ValueError, struct.error, wave.Error):
        raise ValueError("录音格式无法识别，请重新录制") from None


def _silent(raw: bytes):
    """只用标准库算能量，只用 DeepSeek 的机器不需要 numpy。"""
    samples = array("h")
    samples.frombytes(raw[:len(raw) - len(raw) % 2])
    if sys.byteorder == "big":
        samples.byteswap()
    if not len(samples):
        return True
    peak = max(abs(value) for value in samples)
    rms = (sum(value * value for value in samples) / len(samples)) ** 0.5
    return peak < SILENCE_PEAK or rms < SILENCE_RMS * 32768.0


def _hotwords_only(text: str):
    """输出恰好是热词表的回显（中英文标点都算），视为没有识别到内容。"""
    def squash(value):
        return "".join(c for c in value.casefold() if c.isalnum())

    return squash(text) == squash(" ".join(HOTWORDS))


def _finish(text):
    """模型文字原样保留（同音错字由用户在草稿里改）；只有空结果和热词回显算没识别到。"""
    text = (text or "").strip()
    if not text or _hotwords_only(text):
        raise ValueError("没有识别到声音，请重新录制")
    return text


def _local(raw: bytes):
    return _finish(_engine.transcribe(raw))


async def _deepseek_key():
    """优先读环境变量；launchd 环境里没有时，读用户自己配置的钥匙串条目。密钥只在内存里用。"""
    key = (os.environ.get("INKFINCH_DEEPSEEK_API_KEY") or os.environ.get("DEEPSEEK_API_KEY") or "").strip()
    if key:
        return key
    try:
        result = await asyncio.to_thread(
            subprocess.run,
            ["/usr/bin/security", "find-generic-password", "-s", DEEPSEEK_KEYCHAIN_SERVICE, "-w"],
            capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    if result.returncode != 0:
        return ""
    return result.stdout.decode("utf-8", "replace").strip()


def _deepseek_error(status: int):
    if status in (400, 413):
        return ValueError("录音格式云端无法识别，请重新录制")
    if status == 401:
        return ValueError("DeepSeek API Key 无效，请在本机检查后重试")
    if status == 402:
        return ValueError("DeepSeek 账户余额不足，请在本机处理")
    return RuntimeError("云端识别暂时不可用，请稍后重试")


async def _deepseek(audio: bytes):
    try:
        import httpx
    except ImportError as error:
        raise RuntimeError(f"云端识别依赖未安装：{error.name}") from None
    key = await _deepseek_key()
    if not key:
        raise ValueError("还没有配置 DeepSeek API Key，请在本机设置后重试")
    try:
        async with httpx.AsyncClient(timeout=DEEPSEEK_TIMEOUT_SEC) as client:
            response = await client.post(
                DEEPSEEK_URL,
                headers={"Authorization": f"Bearer {key}"},
                files={"file": ("speech.wav", audio, "audio/wav")},
            )
    except httpx.HTTPError:
        raise RuntimeError("云端识别连接失败，请检查网络后重试") from None
    if response.status_code != 200:
        raise _deepseek_error(response.status_code)
    try:
        text = response.json()["text"]
    except (ValueError, KeyError, TypeError):
        raise RuntimeError("云端识别返回了无法读取的结果，请稍后重试") from None
    return _finish(text if isinstance(text, str) else "")


async def transcribe(audio: bytes, provider: str) -> str:
    """把一段录音转成文字。provider 只能是 qwen 或 deepseek。"""
    if provider not in PROVIDERS:
        raise ValueError("识别引擎参数无效")
    raw = _pcm(audio)
    if _silent(raw):
        raise ValueError("没有识别到声音，请重新录制")
    if provider == "qwen":
        return await asyncio.get_running_loop().run_in_executor(_pool, _local, raw)
    # 云端只能由本机设置显式开启；设置里仍是 qwen 时，任何请求都不会上传音频。
    if asr_provider() != "deepseek":
        raise ValueError("云端识别未开启，请在 Mac 上切换识别引擎")
    return await _deepseek(audio)
