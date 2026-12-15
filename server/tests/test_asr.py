"""语音识别：静音判断、本机引擎的线程与取消、DeepSeek 的请求契约。

DeepSeek 全部走 httpx.MockTransport，不会发出任何真实请求，也不上传任何音频。
密钥用测试专用的假值，并把 security 子进程替身掉，保证不会去读用户真实的钥匙串。
"""

import asyncio
import builtins
import importlib.util
import io
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import asr, config

try:
    import httpx
    HTTPX_MISSING = ""
except ImportError as error:      # 没有 httpx 的环境：整体跳过 DeepSeek 契约测试
    HTTPX_MISSING = f"httpx 未安装（{error.name}），跳过 DeepSeek 契约测试"

requires_httpx = unittest.skipUnless(not HTTPX_MISSING, HTTPX_MISSING)

FAKE_KEY = "sk-unit-test-not-a-real-key"


def _wav(samples=b"", seconds=None):
    """samples 是小端 int16 的原始字节；给了 seconds 就生成 220 Hz 满幅正弦波。"""
    if seconds is not None:
        samples = struct.pack("<%dh" % int(16000 * seconds),
                              *(int(12000 * math.sin(2 * math.pi * 220 * i / 16000))
                                for i in range(int(16000 * seconds))))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(samples)
    return buffer.getvalue()


def _attenuate(wav_bytes, db):
    """把一段 16 kHz 单声道 PCM16 WAV 整体衰减 db（负数变小声），模拟离麦克风较远。"""
    with wave.open(io.BytesIO(wav_bytes), "rb") as source:
        frames = source.readframes(source.getnframes())
    values = struct.unpack("<%dh" % (len(frames) // 2), frames)
    scaled = [max(-32768, min(32767, round(value * 10 ** (db / 20)))) for value in values]
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(16000)
        target.writeframes(struct.pack("<%dh" % len(scaled), *scaled))
    return buffer.getvalue()


def _read_wav(wav_bytes):
    with wave.open(io.BytesIO(wav_bytes), "rb") as source:
        return source.readframes(source.getnframes())


class ImportBoundaryTests(unittest.TestCase):
    def test_importing_the_module_needs_neither_numpy_nor_mlx(self):
        # 只用 DeepSeek 的机器：导入 app.asr 本身不能拉起 numpy / mlx，云端路径全程不碰它们。
        script = """
import asyncio, builtins, io, os, struct, sys, wave
real_import = builtins.__import__
def no_native(name, *args, **kwargs):
    if name.split(".")[0] in {"numpy", "mlx", "mlx_audio"}:
        raise ImportError("blocked " + name, name=name.split(".")[0])
    return real_import(name, *args, **kwargs)
builtins.__import__ = no_native
sys.modules["httpx"] = None            # 连 httpx 都不装，只验证依赖边界
try:
    import app.asr as asr
except ImportError as error:
    sys.exit("app.asr 导入失败: " + str(error))
native = sorted(m for m in sys.modules if m.split(".")[0] in {"numpy", "mlx", "mlx_audio"})
sys.exit("导入了原生依赖: %s" % native if native else 0)
"""
        result = subprocess.run([sys.executable, "-B", "-c", script], capture_output=True, text=True, timeout=30,
                                env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1])))
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)


def _importable(name):
    """这个包当前能不能导入。只做检查，失败时不留下半截模块。"""
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


class AsrCase(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"INKFINCH_DEEPSEEK_API_KEY": FAKE_KEY, "DEEPSEEK_API_KEY": ""}))
        self.enterContext(patch.object(asr.subprocess, "run", side_effect=AssertionError("不该去读钥匙串")))


class ProviderGateTests(AsrCase):
    def test_unknown_provider_is_rejected(self):
        with self.assertRaises(ValueError):
            asyncio.run(asr.transcribe(_wav(seconds=0.2), "whisper"))

    def test_silent_audio_is_rejected_without_loading_the_model_or_calling_the_cloud(self):
        cases = {
            "digital silence": _wav(b"\x00" * 32000),
            "1 LSB noise": _wav(b"\x01\x00\xff\xff" * 8000),
            "dc offset": _wav(b"\x03\x00" * 16000),
            # 整体 RMS 低于 -65 dBFS：30 秒里零星几个采样点同样算没在说话。
            "sparse clicks": _wav(struct.pack("<4h", 2000, -2000, 2000, -2000) + b"\x00" * (16000 * 30 - 8)),
            "near-silence noise": _wav(b"\x01\x00\xff\xff" * 16000 * 30),
        }
        for label, audio in cases.items():
            with self.subTest(label=label):
                with patch.object(asr, "_local", side_effect=AssertionError("静音不应跑模型")), \
                        patch.object(asr, "_deepseek", side_effect=AssertionError("静音不应上传")):
                    for provider in ("qwen", "deepseek"):
                        with self.assertRaises(ValueError) as caught:
                            asyncio.run(asr.transcribe(audio, provider))
                        self.assertEqual(str(caught.exception), "没有识别到声音，请重新录制")

    def test_cloud_never_runs_unless_the_mac_opted_in(self):
        with patch.object(asr, "asr_provider", return_value="qwen"), \
                patch.object(asr, "_deepseek", side_effect=AssertionError("默认设置下不应上传")):
            with self.assertRaises(ValueError) as caught:
                asyncio.run(asr.transcribe(_wav(seconds=0.2), "deepseek"))
        self.assertEqual(str(caught.exception), "云端识别未开启，请在 Mac 上切换识别引擎")

    def test_silence_gate_uses_only_the_standard_library(self):
        # 只用 DeepSeek 的机器没有 numpy：静音判断不能导入 numpy，也不能导入 mlx。
        real_import = builtins.__import__
        imported = []

        def recording(name, *args, **kwargs):
            imported.append(name)
            return real_import(name, *args, **kwargs)

        with patch.object(builtins, "__import__", recording):
            self.assertTrue(asr._silent(b"\x00" * 3200))
            self.assertFalse(asr._silent(b"\x00\x30" * 3200))
        self.assertFalse({"numpy", "mlx", "mlx_audio"} & set(imported))


class LocalEngineTests(AsrCase):
    def test_local_runs_on_one_dedicated_thread_and_survives_cancellation(self):
        main_thread = threading.get_ident()
        workers = set()

        class Engine:
            def transcribe(self, samples):
                workers.add(threading.get_ident())
                time.sleep(0.25)
                return "本机结果"

        with patch.object(asr, "_engine", Engine()):
            async def scenario():
                first = asyncio.ensure_future(asr.transcribe(_wav(seconds=0.2), "qwen"))
                await asyncio.sleep(0.05)
                first.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await first
                # 上一条推理仍占着唯一的工作线程；这一条排在它后面，照常得到结果。
                ticks = 0
                waiter = asyncio.ensure_future(asr.transcribe(_wav(seconds=0.2), "qwen"))
                while not waiter.done():
                    ticks += 1
                    await asyncio.sleep(0.01)
                self.assertEqual(await waiter, "本机结果")
                self.assertGreater(ticks, 15)        # 等待期间事件循环一直在响应

            asyncio.run(scenario())
        self.assertEqual(len(workers), 1)
        self.assertNotIn(main_thread, workers)

    def test_model_load_failure_is_a_safe_runtime_error_and_never_falls_back(self):
        for failure in (RuntimeError("本机识别依赖未安装：mlx_audio"), RuntimeError("本机识别模型未安装")):
            with self.subTest(failure=failure), \
                    patch.object(asr, "_load_model", side_effect=failure), \
                    patch.object(asr, "_deepseek", side_effect=AssertionError("本地失败不应转云端")), \
                    patch.object(asr, "asr_provider", return_value="deepseek"):
                with self.assertRaises(RuntimeError) as caught:
                    asyncio.run(asr.transcribe(_wav(seconds=0.2), "qwen"))
                self.assertEqual(str(caught.exception), str(failure))

    def test_model_dir_must_be_absolute_and_present(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        with patch.dict(os.environ, {"INKFINCH_ASR_MODEL": "relative/path"}):
            with self.assertRaises(RuntimeError) as caught:
                asr._model_dir()
            self.assertEqual(str(caught.exception), "识别模型路径配置无效")
        with patch.dict(os.environ, {"INKFINCH_ASR_MODEL": ""}), patch.object(asr, "DEFAULT_MODEL_DIR", folder):
            with self.assertRaises(RuntimeError) as caught:
                asr._model_dir()
            self.assertNotIn(folder, str(caught.exception))
            Path(folder, "model.safetensors").write_bytes(b"")
            self.assertEqual(asr._model_dir(), folder)

    def test_missing_mlx_or_numpy_is_reported_as_not_installed(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        Path(folder, "model.safetensors").write_bytes(b"")
        real_import = builtins.__import__

        # 模型目录必须在，否则 _model_dir() 会先报「模型未安装」，走不到依赖导入。
        # 缺哪个包就报哪个包，方便用户按提示补装；三种缺法都不能漏出裸 ImportError。
        for absent in ("numpy", "mlx_audio", "mlx"):
            # _load_model 先 import numpy，再 from mlx_audio.stt import load，mlx 由 mlx_audio 内部导入。
            # 排在缺的包前面的那些必须真的装了，否则报出来的是前面那个。
            for needed in {"numpy": (), "mlx_audio": ("numpy",), "mlx": ("numpy", "mlx_audio")}[absent]:
                if not _importable(needed):
                    self.skipTest(f"没有安装 {needed}，无法单独验证缺少 {absent} 的提示")
            def missing(name, *args, absent=absent, **kwargs):
                if name.split(".")[0] == absent:
                    raise ImportError("No module named %r" % name, name=absent)
                return real_import(name, *args, **kwargs)

            with patch.dict(os.environ, {"INKFINCH_ASR_MODEL": folder}), \
                    patch.object(builtins, "__import__", missing):
                with self.assertRaises(RuntimeError) as caught:
                    asr._load_model()
                self.assertEqual(str(caught.exception), f"本机识别依赖未安装：{absent}")

    def test_only_the_hotword_echo_and_empty_output_count_as_no_speech(self):
        for text in ("", "   ", None, ", ".join(asr.HOTWORDS), "，".join(asr.HOTWORDS) + "。",
                     " ".join(asr.HOTWORDS).lower()):
            with self.subTest(text=text), self.assertRaises(ValueError) as caught:
                asr._finish(text)
            self.assertEqual(str(caught.exception), "没有识别到声音，请重新录制")
        # 用户真实说的话原样保留，包括同音错字与重复字，由用户在草稿里修改。
        for text in ("看看 Codex 和 Claude Code 的绘画。", "111", "哈哈哈哈", "  先不要提交代码。  "):
            with self.subTest(text=text):
                self.assertEqual(asr._finish(text), text.strip())


@requires_httpx
class DeepSeekContractTests(AsrCase):
    """真实的 httpx.AsyncClient + MockTransport：只校验我们发出的请求与对响应的处理。"""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(asr, "asr_provider", return_value="deepseek"))
        self.audio = _wav(seconds=0.3)
        self.requests = []

    def _run(self, status, payload, audio=None):
        """按 (状态码, 响应体) 应答，并记下我们发出的请求。"""
        def handler(request):
            self.requests.append(request)
            content = payload if isinstance(payload, bytes) else json.dumps(payload)
            return httpx.Response(status, content=content, headers={"content-type": "application/json"})

        async def scenario():
            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            with patch.object(httpx, "AsyncClient", return_value=client):
                return await asr.transcribe(self.audio if audio is None else audio, "deepseek")
        return asyncio.run(scenario())

    def test_request_matches_the_official_contract_and_text_is_returned(self):
        text = self._run(200, {"request_id": "req-unit", "text": "上海今天天气怎么样？", "duration_ms": 3000})
        self.assertEqual(text, "上海今天天气怎么样？")
        (request,) = self.requests
        self.assertEqual((request.method, str(request.url)), ("POST", "https://api.deepseek.com/v1/tools/asr"))
        self.assertEqual(request.headers["authorization"], f"Bearer {FAKE_KEY}")
        content_type = request.headers["content-type"]
        self.assertTrue(content_type.startswith("multipart/form-data; boundary="), content_type)
        body = request.content
        # multipart 里只有 file 一个字段，类型是 audio/wav，正文就是原始 WAV；没有 model / language 字段。
        self.assertIn(b'Content-Disposition: form-data; name="file"; filename="speech.wav"', body)
        self.assertIn(b"Content-Type: audio/wav", body)
        self.assertIn(self.audio, body)
        self.assertEqual(body.count(b"Content-Disposition:"), 1)
        self.assertNotIn(b'name="model"', body)
        self.assertNotIn(b'name="language"', body)
        self.assertNotIn(FAKE_KEY.encode(), body)

    def test_silent_audio_is_never_uploaded(self):
        with self.assertRaises(ValueError):
            self._run(200, {"text": "FastAPI, Codex"}, audio=_wav(b"\x00" * 32000))
        self.assertEqual(self.requests, [])

    def test_missing_key_is_a_recoverable_error_and_sends_nothing(self):
        with patch.dict(os.environ, {"INKFINCH_DEEPSEEK_API_KEY": "", "DEEPSEEK_API_KEY": "  "}), \
                patch.object(asr.subprocess, "run", return_value=SimpleNamespace(returncode=44, stdout=b"")):
            with self.assertRaises(ValueError) as caught:
                self._run(200, {"text": "x"})
        self.assertEqual(str(caught.exception), "还没有配置 DeepSeek API Key，请在本机设置后重试")
        self.assertEqual(self.requests, [])

    def test_keychain_fallback_and_environment_precedence(self):
        keychain = SimpleNamespace(returncode=0, stdout=f"{FAKE_KEY}-keychain\n".encode())
        with patch.dict(os.environ, {"INKFINCH_DEEPSEEK_API_KEY": "", "DEEPSEEK_API_KEY": ""}), \
                patch.object(asr.subprocess, "run", return_value=keychain) as run:
            self.assertEqual(self._run(200, {"text": "钥匙串来的"}), "钥匙串来的")
        (call,) = run.call_args_list
        self.assertEqual(call.args[0], ["/usr/bin/security", "find-generic-password", "-s", "InkFinch.DeepSeek", "-w"])
        self.assertEqual(self.requests[0].headers["authorization"], f"Bearer {FAKE_KEY}-keychain")

    def test_errors_are_mapped_to_safe_chinese_messages(self):
        cases = [
            (400, ValueError, "录音格式云端无法识别，请重新录制"),
            (413, ValueError, "录音格式云端无法识别，请重新录制"),
            (401, ValueError, "DeepSeek API Key 无效，请在本机检查后重试"),
            (402, ValueError, "DeepSeek 账户余额不足，请在本机处理"),
            (408, RuntimeError, "云端识别暂时不可用，请稍后重试"),
            (429, RuntimeError, "云端识别暂时不可用，请稍后重试"),
            (503, RuntimeError, "云端识别暂时不可用，请稍后重试"),
            (504, RuntimeError, "云端识别暂时不可用，请稍后重试"),
            (500, RuntimeError, "云端识别暂时不可用，请稍后重试"),
        ]
        for status, kind, message in cases:
            with self.subTest(status=status):
                self.requests.clear()
                with self.assertRaises(kind) as caught:
                    self._run(status, {"error": "upstream detail"})
                self.assertEqual(str(caught.exception), message)
                self.assertNotIn("upstream detail", str(caught.exception))
                self.assertNotIn(FAKE_KEY, str(caught.exception))

    def test_unreadable_response_and_empty_text(self):
        # 响应体不是 JSON、缺字段、类型不对：都是可重试的运行错误，不泄露原始内容。
        for payload in (b"not json", b"{}", b'{"error": "private upstream detail"}'):
            with self.subTest(payload=payload), self.assertRaises(RuntimeError) as caught:
                self._run(200, payload)
            self.assertEqual(str(caught.exception), "云端识别返回了无法读取的结果，请稍后重试")
        # 服务返回了空文本、非字符串或热词回显：按没识别到声音处理。
        for payload in ({"text": ""}, {"text": "  "}, {"text": 5}, {"text": None},
                        {"text": ", ".join(asr.HOTWORDS)}):
            with self.subTest(payload=payload), self.assertRaises(ValueError) as caught:
                self._run(200, payload)
            self.assertEqual(str(caught.exception), "没有识别到声音，请重新录制")

    def test_network_failure_is_a_safe_runtime_error(self):
        def handler(request):
            raise httpx.ConnectError("private upstream detail", request=request)

        async def scenario():
            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            with patch.object(httpx, "AsyncClient", return_value=client):
                with self.assertRaises(RuntimeError) as caught:
                    await asr.transcribe(self.audio, "deepseek")
            self.assertEqual(str(caught.exception), "云端识别连接失败，请检查网络后重试")
            self.assertNotIn("private upstream detail", str(caught.exception))

        asyncio.run(scenario())

    def test_cancelling_the_request_stops_waiting_without_uploading_more(self):
        """真实网络等待是可取消的：用户点取消后立刻返回，不会等到云端应答。"""
        started = asyncio.Event()

        def handler(request):
            async def respond():
                started.set()
                await asyncio.sleep(5)          # 模拟云端迟迟不返回
                return httpx.Response(200, json={"text": "too late"})
            return respond()

        async def scenario():
            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            with patch.object(httpx, "AsyncClient", return_value=client):
                task = asyncio.ensure_future(asr.transcribe(self.audio, "deepseek"))
                await started.wait()
                task.cancel()
                began = time.monotonic()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertLess(time.monotonic() - began, 1)

        asyncio.run(scenario())

    def test_deepseek_path_works_without_numpy_or_mlx(self):
        # 同一进程里把 numpy / mlx 全部设为不可导入，DeepSeek 仍能完整走通。
        real_import = builtins.__import__

        def no_native(name, *args, **kwargs):
            if name.split(".")[0] in {"numpy", "mlx", "mlx_audio"}:
                raise ImportError("No module named %r" % name, name=name.split(".")[0])
            return real_import(name, *args, **kwargs)

        with patch.object(builtins, "__import__", no_native), \
                patch.dict(sys.modules, {name: None for name in ("numpy", "mlx", "mlx_audio")}):
            self.assertEqual(self._run(200, {"text": "没有原生依赖也能用"}), "没有原生依赖也能用")
            with self.assertRaises(RuntimeError):
                asyncio.run(asr.transcribe(self.audio, "qwen"))

    def test_missing_httpx_is_reported_clearly(self):
        real_import = builtins.__import__

        def missing(name, *args, **kwargs):
            if name == "httpx":
                raise ImportError("No module named 'httpx'", name="httpx")
            return real_import(name, *args, **kwargs)

        with patch.object(builtins, "__import__", missing), self.assertRaises(RuntimeError) as caught:
            asyncio.run(asr._deepseek(self.audio))
        self.assertEqual(str(caught.exception), "云端识别依赖未安装：httpx")


class RealModelTests(unittest.TestCase):
    """真实模型。需要 INKFINCH_ASR_MODEL 指向已安装的模型，以及 build/voice-verify 下的两段录音。"""

    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"INKFINCH_DEEPSEEK_API_KEY": FAKE_KEY}))
        self.enterContext(patch.object(asr.subprocess, "run", side_effect=AssertionError("不该去读钥匙串")))
        self.fixtures = Path(__file__).resolve().parents[2] / "build" / "voice-verify"
        # 与生产用同一个判定：模型目录里要有 model.safetensors；另外还需要两段非敏感的录音样本。
        try:
            asr._model_dir()
        except RuntimeError:
            self.skipTest("本机没有已安装的识别模型，跳过真实模型测试")
        if not all((self.fixtures / name).is_file() for name in ("test.wav", "terms.wav")):
            self.skipTest("缺少 build/voice-verify 下的录音样本，跳过真实模型测试")

    def test_real_clips_produce_the_expected_draft_text(self):
        expected = {
            "test.wav": "先不要提交代码，请把录音按钮缩小一点，再把错误提示放到右上角。",
            "terms.wav": "先不要改代码，请检查一下 FastAPI 和 Android 的连接，再看看 Codex 和 Claude Code 的绘画。",
        }
        clips = {name: (self.fixtures / name).read_bytes() for name in expected}

        async def scenario():
            for name, text in expected.items():
                self.assertEqual(await asr.transcribe(clips[name], "qwen"), text)
            # 同一段真实语音小声 20 dB 仍完整转写：静音门槛没有误伤小声说话。
            self.assertEqual(await asr.transcribe(_attenuate(clips["terms.wav"], -20), "qwen"), expected["terms.wav"])

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
