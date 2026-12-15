"""语音回复：设备配对、短期会话、插件登记、投递账本与 HTTPS 接口。

全部状态在临时目录下，与 ~/.agentdesk 的真实数据隔离。
"""

import asyncio
import base64
import hashlib
import io
import json
import socket
import ssl
import stat
import tempfile
import threading
import time
import unittest
import uuid
import wave
from pathlib import Path
from unittest.mock import patch

try:
    import httpx
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from fastapi.testclient import TestClient

    from app import board, config, devices as dev, main, plugin_api, voice
    from app.devices import AuthError, DeviceManager, cert_fingerprint, ensure_certificate, open_pair_window
    from app import asr
    from app.replies import (ACCEPT_WINDOW_MS, CLAIM_WINDOW_MS, ReplyError, ReplyLedger, ReplyService)
    from app.voice import BoardState, Transcriptions, build_voice_app, validate_wav
    VOICE_DEPS = ""
except ImportError as error:
    VOICE_DEPS = f"语音回复依赖未安装（{error.name}），跳过语音回复测试"


requires_voice = unittest.skipUnless(not VOICE_DEPS, VOICE_DEPS)

SESSION_ID = "0195f0aa-1111-7111-8111-00000000000a"


def _key():
    key = ec.generate_private_key(ec.SECP256R1())
    public = base64.b64encode(key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode()
    return key, public


def _sign(key, message):
    return base64.b64encode(key.sign(message.encode(), ec.ECDSA(hashes.SHA256()))).decode()


def _wav(seconds=0.1, channels=1, width=2, rate=16000):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as stream:
        stream.setnchannels(channels)
        stream.setsampwidth(width)
        stream.setframerate(rate)
        stream.writeframes(b"\x00" * width * channels * int(rate * seconds))
    return buffer.getvalue()


class VoiceCase(unittest.TestCase):
    """临时目录：voice 状态与插件套接字都在这里，不触碰 ~/.agentdesk。"""

    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.voice_dir, self.reply_dir = tmp / "voice", tmp / "reply"
        self.enterContext(patch.object(config, "VOICE_DIR", self.voice_dir))
        self.enterContext(patch.object(plugin_api, "SOCKET_DIR", self.reply_dir))
        config.voice_dir(create=True)


@requires_voice
class CertificateAndProviderTests(VoiceCase):
    def test_fingerprint_is_whole_der_and_stable_across_restarts(self):
        fingerprint = cert_fingerprint(ensure_certificate())
        self.assertEqual(fingerprint, cert_fingerprint(ensure_certificate()))
        self.assertEqual(fingerprint, cert_fingerprint())
        cert = dev._cert_key((self.voice_dir / "tls.pem").read_bytes())[0]
        self.assertEqual(fingerprint, hashlib.sha256(
            cert.public_bytes(serialization.Encoding.DER)).hexdigest()[:16])
        spki = cert.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        self.assertNotEqual(fingerprint, hashlib.sha256(spki).hexdigest()[:16])
        names = {str(n.value) for n in cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value}
        self.assertEqual((cert.subject.rfc4514_string(), {"127.0.0.1", "localhost"} <= names), ("CN=InkFinch", True))
        self.assertEqual(stat.S_IMODE((self.voice_dir / "tls.pem").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.voice_dir.stat().st_mode), 0o700)

    def test_private_directory_refuses_group_or_other_access(self):
        self.voice_dir.chmod(0o750)
        with self.assertRaises(PermissionError):
            config.voice_dir()

    def test_provider_defaults_to_qwen_and_writes_atomically(self):
        self.assertEqual(config.asr_provider(), "qwen")
        self.assertEqual(config.set_asr_provider("deepseek"), "deepseek")
        self.assertEqual((self.voice_dir / "provider").read_text(), "deepseek")
        self.assertEqual(stat.S_IMODE((self.voice_dir / "provider").stat().st_mode), 0o600)
        with self.assertRaises(ValueError):
            config.set_asr_provider("cloud")
        self.assertEqual(config.asr_provider(), "deepseek")


@requires_voice
class DevicePairingTests(VoiceCase):
    def test_pair_challenge_auth_and_revocation(self):
        key, public = _key()
        manager = DeviceManager()
        code, _ = open_pair_window()
        device_id = manager.pair(code, public)
        code, _ = open_pair_window()                # 仍有效时重复配对沿用同一身份
        self.assertEqual(manager.pair(code, public), device_id)
        with self.assertRaises(AuthError):
            manager.pair(code, _key()[1])            # 窗口一次性
        challenge = manager.challenge(device_id)
        token, ttl = manager.auth(device_id, _sign(key, challenge))
        self.assertGreater(ttl, 0)
        self.assertEqual(manager.authenticate(token)["id"], device_id)
        with self.assertRaises(AuthError):
            manager.auth(device_id, _sign(key, challenge))   # 挑战只能用一次
        self.assertTrue(manager.revoke(device_id))
        for denied in (lambda: manager.authenticate(token), lambda: manager.challenge(device_id)):
            with self.assertRaises(AuthError):
                denied()
        self.assertFalse(manager.revoke(device_id))
        with self.assertRaises(AuthError):           # 撤销写在磁盘上，运行中的服务立即生效
            DeviceManager().authenticate(token)
        code, _ = open_pair_window()                 # 撤销后同一把密钥得到新的设备身份
        self.assertNotEqual(manager.pair(code, public), device_id)

    def test_wrong_code_is_bounded_and_bad_keys_do_not_consume_attempts(self):
        manager = DeviceManager()
        code, _ = open_pair_window()
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(5):
            with self.assertRaises(AuthError) as caught:
                manager.pair(wrong, _key()[1])
            self.assertEqual(caught.exception.status, 403)
        with self.assertRaises(AuthError) as caught:
            manager.pair(code, _key()[1])
        self.assertIn("次数", caught.exception.detail)
        code, _ = open_pair_window()
        _, public = _key()
        p384 = base64.b64encode(ec.generate_private_key(ec.SECP384R1()).public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode()
        for bad_key in (base64.b64encode(b"not a key").decode(), p384):
            with self.assertRaises(AuthError) as caught:
                manager.pair("000000", bad_key)
            self.assertEqual(caught.exception.status, 400)
        self.assertTrue(manager.pair(code, public))

    def test_bad_signature_unknown_device_and_closed_window(self):
        key, public = _key()
        other, _ = _key()
        manager = DeviceManager()
        with self.assertRaises(AuthError):
            manager.pair("123456", public)
        code, _ = open_pair_window()
        device_id = manager.pair(code, public)
        challenge = manager.challenge(device_id)
        with self.assertRaises(AuthError):
            manager.auth(device_id, _sign(other, challenge))
        for denied in (lambda: manager.challenge("dev_missing"), lambda: manager.authenticate("ifs_forged")):
            with self.assertRaises(AuthError):
                denied()
        code, _ = open_pair_window()
        self.assertNotIn(code, (self.voice_dir / "pair.json").read_text())   # 磁盘只存加盐摘要
        dev.close_pair_window()
        self.assertFalse(dev.pairing_active())
        with self.assertRaises(AuthError):
            dev.redeem_pair_code(code)


@requires_voice
class LedgerTests(VoiceCase):
    def setUp(self):
        super().setUp()
        self.path = self.voice_dir / "replies.db"
        self.ledger = ReplyLedger(self.path)
        self.addCleanup(self.ledger.close)
        self.body = {"messageId": str(uuid.uuid4()), "conversationKey": "a" * 32,
                     "replyRef": "ref_" + "b" * 32, "turnRevision": "turn-1", "text": "你好"}

    def test_same_id_returns_existing_and_different_content_conflicts(self):
        first = self.ledger.accept("dev_a", self.body)
        self.assertEqual(first, {"messageId": self.body["messageId"], "status": "accepted", "message": None})
        self.ledger.set_status("dev_a", self.body["messageId"], "confirmed")
        self.assertEqual(self.ledger.accept("dev_a", self.body)["status"], "confirmed")
        with self.assertRaises(ReplyError) as caught:
            self.ledger.accept("dev_a", dict(self.body, text="不同内容"))
        self.assertEqual(caught.exception.status, 409)
        with self.assertRaises(ReplyError) as caught:
            self.ledger.get("dev_b", self.body["messageId"])
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(self.ledger.accept("dev_b", self.body)["status"], "accepted")   # 设备之间互相隔离

    def test_restart_moves_in_flight_to_unknown_and_identical_resubmit_never_requeues(self):
        self.ledger.accept("dev_a", self.body)
        self.ledger.set_status("dev_a", self.body["messageId"], "claimed")
        self.ledger.close()
        reopened = ReplyLedger(self.path)
        self.addCleanup(reopened.close)
        for status in (reopened.get("dev_a", self.body["messageId"]), reopened.accept("dev_a", self.body)):
            self.assertEqual((status["status"], status["message"]), ("unknown", "service_restarted"))

    def test_invalid_bodies_are_rejected_and_body_never_stored(self):
        for bad in (dict(self.body, messageId="not-a-uuid"), dict(self.body, text="   "),
                    dict(self.body, replyRef="x"), dict(self.body, conversationKey="short"),
                    dict(self.body, turnRevision=""), {}):
            with self.subTest(bad=bad), self.assertRaises(ReplyError) as caught:
                self.ledger.accept("dev_a", bad)
            self.assertEqual(caught.exception.status, 422)
        self.ledger.accept("dev_a", self.body)
        self.assertNotIn("你好".encode(), self.path.read_bytes())


@requires_voice
class PluginFlowTests(VoiceCase):
    def setUp(self):
        super().setUp()
        self.ledger = ReplyLedger(self.voice_dir / "replies.db")
        self.addCleanup(self.ledger.close)
        self.service = ReplyService(self.ledger)
        self.session = uuid.uuid4().hex
        self.wakes = []
        self.service.subscribe(lambda: self.wakes.append(1))

    def register(self, **changes):
        return self.service.register(dict({"tool": "claude", "sessionId": self.session,
                                           "turnId": "turn-1", "idle": True}, **changes))

    def call(self, instance, **changes):
        return dict({"instanceId": instance["instanceId"], "nonce": instance["nonce"],
                     "turnId": "turn-1", "idle": True, "editorEmpty": True}, **changes)

    def state(self, instance):
        return self.service._instances[instance["instanceId"]]

    def body(self, **changes):
        binding = self.service.bindings().get(self.key) or {"replyRef": "ref_" + "0" * 32, "turnRevision": "turn-1"}
        return dict({"messageId": str(uuid.uuid4()), "conversationKey": self.key, "replyRef": binding["replyRef"],
                     "turnRevision": binding["turnRevision"], "text": "继续"}, **changes)

    def submit(self, device="dev_a", **changes):
        return self.service.submit(device, self.body(**changes))

    def age(self, instance, record, window):
        """把某条记录的时间戳拨到窗口之外，模拟等待超时。"""
        self.state(instance)[record]["at"] -= window

    def ack(self, instance, claimed, outcome="confirmed", **extra):
        return self.service.ack(self.call(instance, messageId=claimed["messageId"], ticket=claimed["ticket"],
                                          outcome=outcome, **extra))

    @property
    def key(self):
        return self.service.conversation_key("claude", self.session)

    def test_register_poll_ack_confirm(self):
        instance = self.register()
        self.assertEqual(instance["leaseMs"], 30000)
        self.assertTrue(self.service.bindings()[self.key]["canSend"])
        self.assertEqual(self.service.poll(self.call(instance)), {"messageId": None})
        record = self.submit()
        self.assertFalse(self.service.bindings()[self.key]["canSend"])
        claimed = self.service.poll(self.call(instance))
        self.assertEqual((claimed["messageId"], claimed["text"]), (record["messageId"], "继续"))
        self.assertEqual(self.service.status("dev_a", record["messageId"])["status"], "claimed")
        self.assertEqual(self.service.poll(self.call(instance)), {"messageId": None})   # 只领取一次
        self.assertEqual(self.ack(instance, claimed), {"ok": True})
        self.assertEqual(self.service.status("dev_a", record["messageId"])["status"], "confirmed")
        with self.assertRaises(ReplyError) as caught:
            self.ack(instance, claimed)
        self.assertEqual(caught.exception.status, 409)
        # 交接之后实例里不再有正文。
        self.assertNotIn("继续", json.dumps(self.state(instance), ensure_ascii=False))

    def test_desktop_binding_requires_same_turn_and_idle_board(self):
        for kind in ("DSH", "CODEX"):
            key = self.service.conversation_key(kind.lower(), self.session)
            self.register(tool=kind.lower())
            for state, turn, allowed in [("idle", "turn-1", True), ("idle", "turn-2", False),
                                         ("waiting", "turn-1", False), ("running", "turn-1", False)]:
                row = {"kind": kind, "conversationKey": key, "turnId": turn, "state": state}
                board._decorate([row], self.service.bindings(), self.service.live_states())
                self.assertEqual((row["state"], row["reply"]["canSend"]), (state, allowed))
                self.assertEqual(bool(row["reply"]["replyRef"]), allowed)

    def test_unregistration_revokes_immediately_and_never_redelivers(self):
        for claimed, expected in [(False, "rejected"), (True, "unknown")]:
            instance = self.register()
            record = self.submit()
            if claimed:
                self.service.poll(self.call(instance))
            with self.assertRaises(ReplyError):
                self.service.unregister(dict(instance, nonce="other"))
            self.assertTrue(self.service.unregister(instance)["ok"])
            self.assertNotIn(self.key, self.service.bindings())
            self.assertEqual(self.service.status("dev_a", record["messageId"])["status"], expected)

    def test_same_session_is_ambiguous_and_nonce_is_required(self):
        first = self.register()
        with self.assertRaises(ReplyError) as caught:
            self.register()
        self.assertEqual(caught.exception.detail, "session_ambiguous")
        other = self.register(tool="pi")       # 另一个工具的同一 sessionId 不冲突
        self.assertNotEqual(self.service.conversation_key("pi", self.session), self.key)
        for forged in (self.call(first, nonce="wrong"), self.call(other, instanceId="ins_forged")):
            with self.assertRaises(ReplyError) as caught:
                self.service.poll(forged)
            self.assertEqual(caught.exception.status, 404)
        self.assertEqual(len(self.service.live_states()), 2)

    def test_turn_change_rejects_pending_and_rotates_reply_ref(self):
        instance = self.register()
        before = self.service.bindings()[self.key]["replyRef"]
        stale = self.submit()
        self.service.report(self.call(instance, turnId="turn-2", state="running"))
        self.assertEqual(self.service.status("dev_a", stale["messageId"])["status"], "rejected")
        self.assertNotEqual(before, self.service.bindings()[self.key]["replyRef"])
        # 旧 replyRef、伪造的 replyRef、旧回合，一律 409。
        for bad in ({"replyRef": before, "turnRevision": "turn-2"},
                    {"replyRef": "ref_" + "0" * 32, "turnRevision": "turn-2"}, {"turnRevision": "turn-1"}):
            with self.assertRaises(ReplyError) as caught:
                self.submit(**bad)
            self.assertEqual(caught.exception.status, 409)

    def test_busy_waiting_and_editor_text_reject_immediately(self):
        instance = self.register()
        pending = self.submit()
        self.service.report(self.call(instance, state="waiting", kind="approval"))
        status = self.service.status("dev_a", pending["messageId"])
        self.assertEqual((status["status"], status["message"]), ("rejected", "session_busy"))
        self.assertEqual(self.service.bindings()[self.key]["reason"], "等待输入")
        with self.assertRaises(ReplyError) as caught:
            self.submit()
        self.assertEqual(caught.exception.status, 423)
        with self.assertRaises(ReplyError):
            self.service.report(self.call(instance, state="running", outcome="failed"))
        self.service.report(self.call(instance, state="idle"))
        editor = self.submit()
        self.assertEqual(self.service.poll(self.call(instance, editorEmpty=False)), {"messageId": None})
        self.assertEqual(self.service.status("dev_a", editor["messageId"])["status"], "rejected")

    def test_accepted_times_out_without_a_plugin_poll(self):
        instance = self.register()
        record = self.submit()
        self.age(instance, "pending", ACCEPT_WINDOW_MS)
        status = self.service.status("dev_a", record["messageId"])
        self.assertEqual((status["status"], status["message"]), ("rejected", "session_busy"))
        self.assertTrue(self.service.bindings()[self.key]["canSend"])

    def test_claimed_becomes_unknown_on_query_even_while_lease_is_renewed(self):
        instance = self.register()
        record = self.submit()
        self.service.poll(self.call(instance))
        self.age(instance, "claimed", CLAIM_WINDOW_MS)
        self.service.renew(self.call(instance))                  # 插件仍在续租
        status = self.service.status("dev_a", record["messageId"])
        self.assertEqual((status["status"], status["message"]), ("unknown", "ack_timeout"))
        self.assertTrue(self.service.bindings()[self.key]["canSend"])

    def test_lease_expiry_drops_binding_and_marks_unknown(self):
        instance = self.register()
        record = self.submit()
        self.service.poll(self.call(instance))
        self.state(instance)["lease"] = 0
        self.assertEqual(self.service.bindings(), {})
        with self.assertRaises(ReplyError) as caught:
            self.service.poll(self.call(instance))
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(self.service.status("dev_a", record["messageId"])["status"], "unknown")
        with self.assertRaises(ReplyError) as caught:
            self.submit()
        self.assertEqual(caught.exception.status, 410)

    def test_claimed_then_new_turn_keeps_ticket_valid_for_ack(self):
        instance = self.register()
        record = self.submit()
        claimed = self.service.poll(self.call(instance))
        running = self.call(instance, turnId="turn-2", state="running")
        self.service.report(running)
        with self.assertRaises(ReplyError):
            self.service.ack(dict(running, messageId=record["messageId"], ticket="bad", outcome="confirmed"))
        self.ack(instance, claimed, "unknown", turnId="turn-2", state="running", reason="host restarted")
        status = self.service.status("dev_a", record["messageId"])
        self.assertEqual((status["status"], status["message"]), ("unknown", "host restarted"))

    def test_single_writer_per_instance_across_devices(self):
        instance = self.register()
        first = self.submit("dev_a")
        for device in ("dev_b", "dev_a"):
            with self.assertRaises(ReplyError) as caught:
                self.submit(device)
            self.assertEqual(caught.exception.status, 429)
        self.assertEqual((self.state(instance)["pending"]["messageId"], self.state(instance)["pending"]["deviceId"]),
                         (first["messageId"], "dev_a"))
        claimed = self.service.poll(self.call(instance))
        self.assertEqual(claimed["messageId"], first["messageId"])
        with self.assertRaises(ReplyError) as caught:
            self.submit("dev_b")
        self.assertEqual(caught.exception.status, 429)
        self.assertEqual(self.state(instance)["claimed"]["messageId"], first["messageId"])
        self.ack(instance, claimed)
        self.assertEqual(self.submit("dev_b")["status"], "accepted")   # 结算后另一台设备可以接着发送

    def test_duplicate_message_id_returns_existing_state_and_never_requeues(self):
        instance = self.register()
        body = self.body()
        self.assertEqual(self.service.submit("dev_a", body)["status"], "accepted")
        self.assertEqual(self.service.submit("dev_a", body)["status"], "accepted")
        self.assertEqual(self.state(instance)["pending"]["messageId"], body["messageId"])
        claimed = self.service.poll(self.call(instance))
        self.assertEqual(claimed["messageId"], body["messageId"])
        self.assertEqual(self.service.submit("dev_a", body)["status"], "claimed")
        self.ack(instance, claimed)
        self.assertEqual(self.service.submit("dev_a", body)["status"], "confirmed")
        self.assertEqual(self.service.poll(self.call(instance)), {"messageId": None})
        # 另一台设备用同一个 ID 是另一条记录，按设备隔离；同一 ID 换内容属于冲突。
        self.assertEqual(self.service.submit("dev_b", body)["status"], "accepted")
        with self.assertRaises(ReplyError) as caught:
            self.service.submit("dev_b", dict(body, text="改了"))
        self.assertEqual(caught.exception.status, 409)

    def test_same_message_id_from_another_device_is_a_separate_in_flight_message(self):
        instance = self.register()
        body = self.body()
        self.assertEqual(self.service.submit("dev_a", body)["status"], "accepted")
        # 账本按设备隔离，另一台设备用同一个 ID 发给同一会话也是独立的在途消息。
        with self.assertRaises(ReplyError) as caught:
            self.service.submit("dev_b", body)
        # 该会话已有 dev_a 的消息在途，dev_b 按正常的单写入者规则被拒绝并记账。
        self.assertEqual(caught.exception.status, 429)
        self.assertEqual(self.service.status("dev_b", body["messageId"])["status"], "rejected")
        self.assertEqual(self.state(instance)["pending"]["deviceId"], "dev_a")

    def test_heartbeat_does_not_wake_the_board(self):
        instance = self.register()
        del self.wakes[:]
        for _ in range(5):
            self.service.poll(self.call(instance))
            self.service.renew(self.call(instance))
        self.assertEqual(self.wakes, [])
        self.service.report(self.call(instance, state="running"))
        self.assertEqual(len(self.wakes), 1)

    def test_conversation_key_is_stable_and_opaque(self):
        self.assertEqual(ReplyService(self.ledger).conversation_key("claude", self.session), self.key)
        self.assertNotEqual(ReplyService(self.ledger).conversation_key("pi", self.session), self.key)
        self.assertNotIn(self.session, self.key)
        self.assertEqual(stat.S_IMODE((self.voice_dir / "secret").stat().st_mode), 0o600)


@requires_voice
class HttpApiTests(VoiceCase):
    def setUp(self):
        super().setUp()
        self.ledger = ReplyLedger(self.voice_dir / "replies.db")
        self.addCleanup(self.ledger.close)
        self.replies = ReplyService(self.ledger)
        self.transcriptions = Transcriptions()
        self.manager = DeviceManager()
        self.board = BoardState(self.replies)
        self.app = build_voice_app(self.manager, self.replies, self.board, self.transcriptions)
        self.enterContext(patch.object(board.collect, "scan", return_value=[]))
        self.calls = []

        async def engine(audio, provider):
            self.calls.append(provider)
            return "识别的文字"
        # app.asr 是真实的轻量模块：只替换它的识别函数，测试结束自动还原。
        self.enterContext(patch.object(asr, "transcribe", engine))
        key, public = _key()
        code, _ = open_pair_window()
        self.device_id = self.manager.pair(code, public)
        token, _ = self.manager.auth(self.device_id, _sign(key, self.manager.challenge(self.device_id)))
        self.auth = {"authorization": f"Bearer {token}"}

    def headers(self, **extra):
        headers = {"x-capture-id": str(uuid.uuid4()), "x-asr-provider": "qwen", "content-type": "audio/wav"}
        headers.update(extra)
        return dict(self.auth, **headers)

    def test_anonymous_and_legacy_credentials_never_reach_device_apis(self):
        random_id = str(uuid.uuid4())
        anonymous = [("GET", "/v1/board"), ("GET", "/v1/replies/" + random_id), ("POST", "/v1/replies"),
                     ("POST", "/v1/transcriptions"), ("DELETE", "/v1/transcriptions/" + random_id)]
        with TestClient(self.app) as client:
            self.assertEqual(client.get("/v1/healthz").json(), {"ok": True, "version": config.VERSION})
            for method, path in anonymous:
                with self.subTest(path=path):
                    self.assertEqual(client.request(method, path, content=_wav()).status_code, 401)
            self.assertEqual(client.get("/v1/board", params={"token": "legacy-board-token"}).status_code, 401)
            # 鉴权先于请求体校验：未授权时探不到字段格式。
            self.assertEqual(client.post("/v1/replies", json={"unexpected": 1}).json(), {"detail": "设备未授权"})
            for body, status in ((b"not json", 400), (b"[]", 400), (b'{"unexpected": 1}', 422)):
                self.assertEqual(client.post("/v1/replies", content=body, headers=self.auth).status_code, status)

    def test_only_authenticated_board_updates_mac_phone_age(self):
        with patch.object(voice, "_last_phone", None), TestClient(self.app) as client:
            self.assertEqual(client.get("/v1/board").status_code, 401)
            self.assertIsNone(voice.phone_age())
            self.assertEqual(client.get("/v1/board", headers=self.auth).status_code, 200)
            self.assertLess(voice.phone_age(), 2)
            with patch.object(main, "load_config", return_value={"token": "mac"}), \
                    patch.object(main.app.state, "management", self, create=True):
                self.assertEqual(json.loads(main.api_rows("mac").body)["phoneAge"], voice.phone_age())

    def test_board_long_poll_ignores_time_only_changes_and_tracks_provider(self):
        rows = [{"id": "CC:1:1", "kind": "CC", "state": "idle", "err": "", "since": 1, "finishedAt": 5,
                 "conversationKey": "k" * 32}]
        with patch.object(board.collect, "scan", return_value=rows):
            with TestClient(self.app) as client:
                first = client.get("/v1/board", headers=self.auth).json()
                row = first["rows"][0]
                self.assertEqual((row["outcome"], row["reply"]["canSend"], row["reply"]["reason"]),
                                 ("completed", False, "会话已失效"))
                self.assertEqual((first["provider"], first["collectError"]), ("qwen", None))
                rows[0]["since"] = 999                      # 只有时间字段变化
                with patch.object(board, "LONG_POLL_SEC", 0.2):
                    same = client.get("/v1/board", headers=self.auth, params={"after": first["revision"]})
                self.assertEqual(same.status_code, 204)
                self.assertEqual(client.get("/v1/board", headers=self.auth,
                                            params={"after": "not-a-revision"}).status_code, 200)
                config.set_asr_provider("deepseek")          # 识别引擎是可见内容
                provider = client.get("/v1/board", headers=self.auth, params={"after": first["revision"]}).json()
                self.assertEqual(provider["provider"], "deepseek")
                rows[0]["state"] = "running"
                changed = client.get("/v1/board", headers=self.auth, params={"after": provider["revision"]}).json()
                self.assertEqual(changed["rows"][0]["state"], "running")
                self.assertNotIn(changed["revision"], (provider["revision"], first["revision"]))
                for alert_field in ("since", "finishedAt", "err"):    # 通知判定仍用这些字段
                    self.assertIn(alert_field, changed["rows"][0])

    def test_plugin_report_wakes_a_pending_board_request(self):
        key = self.replies.conversation_key("claude", SESSION_ID)
        rows = [{"id": "CC:1:1", "kind": "CC", "state": "idle", "err": "", "since": 1, "conversationKey": key}]
        instance = self.replies.register({"tool": "claude", "sessionId": SESSION_ID,
                                          "turnId": "turn-1", "idle": True})
        with patch.object(board.collect, "scan", return_value=rows):
            with TestClient(self.app) as client:
                first = client.get("/v1/board", headers=self.auth).json()
                self.assertTrue(first["rows"][0]["reply"]["canSend"])
                result = {}

                def wait():
                    loop = asyncio.new_event_loop()
                    try:
                        loop.run_until_complete(_long_poll(self.app, first["revision"], self.auth, result))
                    finally:
                        loop.close()
                thread = threading.Thread(target=wait)
                thread.start()
                time.sleep(0.4)
                started = time.monotonic()
                self.replies.report({"instanceId": instance["instanceId"], "nonce": instance["nonce"],
                                     "turnId": "turn-1", "state": "running"})
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive())
                self.assertLess(time.monotonic() - started, 3)
                self.assertEqual(result["rows"][0]["state"], "running")
                self.assertFalse(result["rows"][0]["reply"]["canSend"])

    def test_stale_reply_ref_is_rejected_after_the_conversation_appears_twice(self):
        """手机拿到 replyRef 后，采集才发现同一会话出现在两个位置：旧引用失效，在途消息不交出正文。"""
        session = uuid.uuid4().hex
        key = self.replies.conversation_key("claude", session)
        instance = self.replies.register({"tool": "claude", "sessionId": session,
                                          "turnId": "turn-1", "idle": True})
        row = {"id": "CC:1:1", "kind": "CC", "state": "idle", "err": "", "since": 1, "conversationKey": key}
        rows = [row]
        call = {"instanceId": instance["instanceId"], "nonce": instance["nonce"],
                "turnId": "turn-1", "idle": True, "editorEmpty": True}
        with patch.object(board.collect, "scan", return_value=rows), TestClient(self.app) as client:
            first = client.get("/v1/board", headers=self.auth).json()
            self.assertTrue(first["rows"][0]["reply"]["canSend"])
            issued = {"conversationKey": key, "replyRef": first["rows"][0]["reply"]["replyRef"],
                      "turnRevision": "turn-1"}
            # 手机还拿着旧快照，这时另一个位置打开了同一个真实会话。
            rows.append(dict(row, id="CC:2:2"))
            second = client.get("/v1/board", headers=self.auth).json()
            for shown in second["rows"]:
                self.assertEqual((shown["reply"]["canSend"], shown["reply"]["reason"]),
                                 (False, "同一会话出现在多个位置"))
            held = client.post("/v1/replies", json=dict(issued, messageId=str(uuid.uuid4()), text="继续"),
                               headers=self.auth)
            self.assertEqual((held.status_code, held.json()["detail"]), (409, "同一会话出现在多个位置，请先在 Mac 上处理"))
            self.assertEqual(self.replies.poll(call), {"messageId": None})

            # 消息先被接受、之后才出现歧义：插件来领时同样拿不到正文。
            rows.pop()
            reissued = dict(issued, replyRef=client.get("/v1/board", headers=self.auth).json()["rows"][0]["reply"]["replyRef"])
            accepted = client.post("/v1/replies", json=dict(reissued, messageId=str(uuid.uuid4()), text="继续"),
                                   headers=self.auth).json()
            self.assertEqual(accepted["status"], "accepted")
            rows.append(dict(row, id="CC:2:2"))
            client.get("/v1/board", headers=self.auth)
            self.assertEqual(self.replies.poll(call), {"messageId": None})
            status = client.get("/v1/replies/" + accepted["messageId"], headers=self.auth).json()
            self.assertEqual((status["status"], status["message"]), ("rejected", "target_ambiguous"))
            # 歧义消失后引用仍然作废，手机必须拿到新快照才能重发。
            rows.pop()
            client.get("/v1/board", headers=self.auth)
            self.assertEqual(client.post("/v1/replies", json=dict(reissued, messageId=str(uuid.uuid4()), text="继续"),
                                        headers=self.auth).status_code, 409)
            fresh = client.get("/v1/board", headers=self.auth).json()["rows"][0]["reply"]
            self.assertNotIn(fresh["replyRef"], (issued["replyRef"], reissued["replyRef"]))

    def test_board_merges_live_state_and_blocks_duplicate_conversation_rows(self):
        key = self.replies.conversation_key("claude", SESSION_ID)
        rows = [{"id": "CC:1:1", "kind": "CC", "state": "running", "err": "", "since": 1, "conversationKey": key,
                 "turnId": "turn-1", "progress": {"phase": "正在处理任务", "startedAt": 1}}]
        instance = self.replies.register({"tool": "claude", "sessionId": SESSION_ID,
                                          "turnId": "turn-1", "idle": False})

        def report(turn, state, **extra):
            self.replies.report(dict({"instanceId": instance["instanceId"], "nonce": instance["nonce"],
                                      "turnId": turn, "state": state}, **extra))

        def row(client):
            return client.get("/v1/board", headers=self.auth).json()["rows"][0]
        with patch.object(board.collect, "scan", return_value=rows), TestClient(self.app) as client:
            self.assertEqual((row(client)["state"], row(client)["outcome"]), ("running", "unknown"))
            report("turn-1", "waiting", kind="approval")
            self.assertEqual((row(client)["state"], row(client)["attentionKind"]), ("waiting", "approval"))
            report("turn-1", "idle", outcome="failed")
            self.assertEqual((row(client)["outcome"], row(client)["err"]), ("failed", "回合失败"))
            self.assertNotIn("progress", row(client))
            report("turn-1", "idle", outcome="completed")
            self.assertEqual((row(client)["outcome"], row(client)["err"]), ("completed", ""))
            rows[0].update(turnId="turn-2", state="running")
            self.assertEqual(row(client)["state"], "running")     # 旧回合的迟到事件不覆盖新回合
            rows[0]["turnId"] = "turn-1"
            report("turn-1", "idle")
            rows.append(dict(rows[0], id="CC:2:2"))               # 两条采集行指向同一真实会话
            for duplicate in client.get("/v1/board", headers=self.auth).json()["rows"]:
                self.assertEqual((duplicate["reply"]["canSend"], duplicate["reply"]["reason"]),
                                 (False, "同一会话出现在多个位置"))

    def test_scan_failure_is_reported_separately_from_task_failure(self):
        with patch.object(board.collect, "scan", side_effect=OSError("private path")):
            with TestClient(self.app) as client:
                data = client.get("/v1/board", headers=self.auth).json()
        self.assertEqual((data["rows"], data["collectError"]), ([], "采集暂时不可用"))
        self.assertNotIn("private path", json.dumps(data, ensure_ascii=False))

    def test_revoked_device_gets_nothing_from_a_pending_board_request(self):
        """撤销发生在长轮询挂起期间，且之后看板内容有变化：已撤销的设备拿不到新快照。"""
        rows = [{"id": "CC:1:1", "kind": "CC", "state": "idle", "err": "", "since": 1,
                 "title": "private project"}]
        result = {}

        def wait(revision):
            loop = asyncio.new_event_loop()
            try:
                loop.run_until_complete(_long_poll(self.app, revision, self.auth, result))
            finally:
                loop.close()

        with patch.object(board.collect, "scan", return_value=rows), patch.object(board, "LONG_POLL_SEC", 1.5):
            with TestClient(self.app) as client:
                revision = client.get("/v1/board", headers=self.auth).json()["revision"]
            thread = threading.Thread(target=wait, args=(revision,))
            thread.start()
            time.sleep(0.4)
            self.assertTrue(self.manager.revoke(self.device_id))
            rows[0].update(title="changed after revoke", detail="private body")
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(result["status"], 401)
        self.assertNotIn("rows", result)

    def test_transcription_rejections_before_the_engine_runs(self):
        cases = [(_wav(), {"x-asr-provider": "deepseek"}, 409), (b"not wav", {}, 422), (_wav(61), {}, 422),
                 (b"", {}, 413), (_wav(), {"x-capture-id": "not-a-uuid"}, 422), (_wav(), {"x-asr-provider": "cloud"}, 422)]
        with TestClient(self.app) as client:
            for audio, extra, status in cases:
                with self.subTest(extra=extra, status=status):
                    response = client.post("/v1/transcriptions", content=audio, headers=self.headers(**extra))
                    self.assertEqual((response.status_code, "detail" in response.json()), (status, True))
        self.assertEqual(self.calls, [])

    def test_transcription_success_engine_errors_and_cleanup(self):
        capture = str(uuid.uuid4()).upper()
        engines = [(RuntimeError("模型未就绪"), 503, {"detail": "模型未就绪"}),
                   (ValueError("录音为空"), 422, {"detail": "录音为空"}),
                   (KeyError("private model path"), 503, None), ("   ", 422, None)]
        with TestClient(self.app) as client:
            response = client.post("/v1/transcriptions", content=_wav(60), headers=self.headers(**{"x-capture-id": capture}))
            self.assertEqual(response.json(), {"captureId": capture.lower(), "text": "识别的文字"})
            self.assertEqual(self.calls, ["qwen"])
            # 引擎的可读错误原样给出，其余异常不泄露内部信息；空结果不能发送。
            for outcome, status, body in engines:
                async def engine(audio, provider, outcome=outcome):
                    if isinstance(outcome, Exception):
                        raise outcome
                    return outcome
                with self.subTest(outcome=outcome), patch.object(asr, "transcribe", engine):
                    response = client.post("/v1/transcriptions", content=_wav(), headers=self.headers())
                    self.assertEqual((response.status_code, "private" in response.text), (status, False))
                    if body:
                        self.assertEqual(response.json(), body)
        self.assertEqual(self.transcriptions._tasks, {})

    def test_cancel_is_scoped_to_the_owning_device_and_frees_the_slot(self):
        transcriptions = Transcriptions()
        loop = asyncio.new_event_loop()
        self.addCleanup(loop.close)
        started = asyncio.Event()

        async def engine(audio, provider):
            started.set()
            await asyncio.sleep(30)
            return "never"
        asyncio.set_event_loop(loop)
        run = asyncio.ensure_future(transcriptions.start(
            str(uuid.uuid4()), "dev_a", b"audio", "qwen", loop, engine, asyncio.Semaphore(1)))
        loop.run_until_complete(started.wait())
        asyncio.set_event_loop(None)
        self.assertFalse(transcriptions.cancel(str(uuid.uuid4()), "dev_b"))
        self.assertFalse(transcriptions.cancel(next(iter(transcriptions._tasks)), "dev_b"))
        self.assertEqual(len(transcriptions._tasks), 1)            # 其他设备不能取消或移除这条任务
        self.assertTrue(transcriptions.cancel(next(iter(transcriptions._tasks)), "dev_a"))
        with self.assertRaises(asyncio.CancelledError):
            loop.run_until_complete(run)
        self.assertEqual(transcriptions._tasks, {})

    def test_revoked_device_does_not_receive_a_transcription_that_finishes_later(self):
        """识别进行期间设备被撤销：文字不交付，识别槽位照常释放。"""
        release = threading.Event()

        async def engine(audio, provider):
            await asyncio.get_running_loop().run_in_executor(None, release.wait, 5)
            return "private words"

        with patch.object(asr, "transcribe", engine):
            response = {}

            def send():
                with TestClient(self.app) as client:
                    response.update(client.post("/v1/transcriptions", content=_wav(),
                                                headers=self.headers()).json())

            thread = threading.Thread(target=send)
            thread.start()
            deadline = time.monotonic() + 5
            while not self.transcriptions._tasks and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(len(self.transcriptions._tasks), 1)
            self.assertTrue(self.manager.revoke(self.device_id))
            release.set()
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(response["detail"], "设备未授权")
        self.assertNotIn("private words", json.dumps(response))
        self.assertEqual(self.transcriptions._tasks, {})

    def test_reply_end_to_end_over_http(self):
        key = self.replies.conversation_key("pi", SESSION_ID)
        instance = self.replies.register({"tool": "pi", "sessionId": SESSION_ID, "turnId": "t1", "idle": True})
        binding = self.replies.bindings()[key]
        body = {"messageId": str(uuid.uuid4()).upper(), "conversationKey": key, "replyRef": binding["replyRef"],
                "turnRevision": "t1", "text": "继续"}
        call = {"instanceId": instance["instanceId"], "nonce": instance["nonce"],
                "turnId": "t1", "idle": True, "editorEmpty": True}
        with TestClient(self.app) as client:
            # 过期的 replyRef 被拒绝并记账；同一 ID 换内容属于冲突。
            self.assertEqual(client.post("/v1/replies", json=dict(body, replyRef="ref_" + "0" * 32),
                                         headers=self.auth).status_code, 409)
            url = "/v1/replies/" + body["messageId"]
            self.assertEqual(client.get(url, headers=self.auth).json()["status"], "rejected")
            self.assertEqual(client.post("/v1/replies", json=body, headers=self.auth).status_code, 409)
            body["messageId"] = str(uuid.uuid4())
            url = "/v1/replies/" + body["messageId"]
            accepted = client.post("/v1/replies", json=body, headers=self.auth)
            self.assertEqual(accepted.json(), {"messageId": body["messageId"].lower(), "status": "accepted",
                                               "message": None})
            claimed = self.replies.poll(call)
            self.assertEqual((claimed["text"], client.get(url, headers=self.auth).json()["status"]), ("继续", "claimed"))
            self.replies.ack(dict(call, messageId=claimed["messageId"], ticket=claimed["ticket"], outcome="confirmed"))
            self.assertEqual(client.get(url, headers=self.auth).json()["status"], "confirmed")
            self.assertEqual(client.get("/v1/replies/not-a-uuid", headers=self.auth).status_code, 422)
            self.assertEqual(client.get("/v1/replies/" + str(uuid.uuid4()), headers=self.auth).status_code, 404)
            # 相同 ID、相同内容：返回已有状态，不会再次投递。
            self.assertEqual(client.post("/v1/replies", json=body, headers=self.auth).json()["status"], "confirmed")
            self.assertEqual(self.replies.poll(call), {"messageId": None})
            self.assertEqual(client.post("/v1/replies", json=dict(body, text="改了"), headers=self.auth).status_code, 409)
            DeviceManager().revoke(self.device_id)            # 撤销对运行中的服务立即生效
            self.assertEqual(client.get(url, headers=self.auth).status_code, 401)


async def _long_poll(app, revision, headers, result):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/v1/board", headers=headers, params={"after": revision})
        result["status"] = response.status_code
        if response.status_code == 200:
            result.update(response.json())


@requires_voice
class PluginSocketTests(VoiceCase):
    def test_bind_never_unlinks_unrelated_files_or_a_live_server(self):
        path = plugin_api.socket_path()
        path.parent.mkdir(mode=0o700)
        path.write_text("important")
        with self.assertRaises(FileExistsError):
            plugin_api._bind_socket(path)
        self.assertEqual(path.read_text(), "important")
        path.unlink()
        live = plugin_api._bind_socket(path)
        self.addCleanup(live.close)
        with self.assertRaises(FileExistsError):
            plugin_api._bind_socket(path)
        live.close()
        stale = plugin_api._bind_socket(path)      # 崩溃后留下的旧套接字没有进程监听，可以替换
        self.addCleanup(stale.close)

    def test_socket_is_private_and_rejects_shared_directories(self):
        path = plugin_api.socket_path()
        server = plugin_api._bind_socket(path)
        self.addCleanup(server.close)
        self.assertEqual((stat.S_IMODE(path.parent.stat().st_mode), stat.S_IMODE(path.stat().st_mode)), (0o700, 0o600))
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.connect(str(path))
            server.accept()[0].close()
        self.reply_dir.chmod(0o755)
        with self.assertRaises(PermissionError):
            plugin_api._bind_socket(path)

    def test_plugin_http_over_unix_socket_end_to_end(self):
        """真实的本机 HTTP 套接字：登记、领取、回执，以及歧义时拒绝。"""
        ledger = ReplyLedger(self.voice_dir / "replies.db")
        self.addCleanup(ledger.close)
        service = ReplyService(ledger)
        self.addCleanup(plugin_api.stop, plugin_api.serve_plugin(service))
        transport = httpx.HTTPTransport(uds=str(self.reply_dir / "reply.sock"))
        with httpx.Client(transport=transport, base_url="http://inkfinch.local") as client:
            def post(path, **body):
                deadline = time.monotonic() + 5
                while True:
                    try:
                        return client.post(path, json=body)
                    except httpx.TransportError:       # 监听线程还在启动
                        if time.monotonic() > deadline:
                            raise
                        time.sleep(0.05)
            register = {"tool": "claude", "sessionId": SESSION_ID, "turnId": "t1", "idle": True}
            instance = post("/register", **register).json()
            self.assertEqual(instance["leaseMs"], 30000)
            self.assertEqual(post("/register", **register).json(), {"detail": "session_ambiguous"})
            key = service.conversation_key("claude", SESSION_ID)
            text = "中文 \"引号\"\n第二行 /command"
            message_id = str(uuid.uuid4())
            service.submit("dev_a", {"messageId": message_id, "conversationKey": key,
                                     "replyRef": service.bindings()[key]["replyRef"], "turnRevision": "t1", "text": text})
            call = {"instanceId": instance["instanceId"], "nonce": instance["nonce"],
                    "turnId": "t1", "idle": True, "editorEmpty": True}
            self.assertEqual(post("/poll", **call).json()["text"], text)
            self.assertEqual(post("/ack", **dict(call, messageId=message_id, ticket="forged",
                                                 outcome="confirmed")).status_code, 409)
            claimed_ticket = service._instances[instance["instanceId"]]["claimed"]["ticket"]
            self.assertEqual(post("/ack", **dict(call, messageId=message_id, ticket=claimed_ticket,
                                                 outcome="confirmed")).json(), {"ok": True})
            self.assertEqual(service.status("dev_a", message_id)["status"], "confirmed")
            self.assertEqual(post("/report", **dict(call, state="running")).json(), {"ok": True})
            self.assertEqual(client.get("/v1/board").status_code, 404)     # 本机套接字上没有设备接口
            for bad in (b"not json", b"[]", b"{}", b'{"instanceId":"ins_gone"}'):
                response = client.post("/poll", content=bad)
                self.assertEqual(response.status_code, 400)   # 非对象或缺少字段的请求不会变成 500
            self.assertEqual(client.post("/poll", content=json.dumps(
                dict(call, instanceId="ins_gone"))).status_code, 404)   # 字段齐全但实例已失效

    def test_real_server_boot_starts_tls_and_plugin_socket(self):
        """走真实的 main.start_voice_server()：HTTPS 与本机套接字同时可用，接口互不串挂。"""
        fingerprint = cert_fingerprint(ensure_certificate())
        with patch.object(main, "TLS_PORT", 0), patch.object(main, "VOICE_DIR", self.voice_dir), \
                patch.object(board.collect, "scan", return_value=[]):
            https, plugin = main.start_voice_server()
            self.addCleanup(plugin_api.stop, plugin)
            self.addCleanup(plugin_api.stop, https)
            deadline = time.monotonic() + 10
            port = None
            while time.monotonic() < deadline and not port:
                for listener in getattr(https, "servers", []):
                    for sock in listener.sockets:
                        if sock.fileno() >= 0 and sock.getsockname()[1]:
                            port = sock.getsockname()[1]
                time.sleep(0.05)
            self.assertTrue(port, "HTTPS 监听器没有启动")
            context = ssl.create_default_context(cafile=str(self.voice_dir / "tls.pem"))
            with httpx.Client(verify=context, base_url=f"https://127.0.0.1:{port}") as client, \
                    httpx.Client(transport=httpx.HTTPTransport(uds=str(self.reply_dir / "reply.sock")),
                                 base_url="http://inkfinch.local") as local:
                deadline = time.monotonic() + 10
                while True:
                    try:
                        health = client.get("/v1/healthz")
                        break
                    except httpx.TransportError:
                        if time.monotonic() > deadline:
                            raise
                        time.sleep(0.05)
                self.assertEqual(health.json()["ok"], True)
                self.assertEqual(client.get("/api.json").status_code, 404)           # 旧接口不挂在 8100 上
                self.assertEqual(client.post("/register", json={}).status_code, 404)  # 插件接口不挂在 HTTPS 上
                self.assertEqual(client.get("/v1/board").status_code, 401)           # 旧看板凭据进不来
                self.assertEqual(local.get("/v1/healthz").status_code, 404)          # 设备接口不挂在套接字上
                self.assertEqual(local.post("/register", json={}).status_code, 400)
            self.assertEqual(cert_fingerprint(), fingerprint)


@requires_voice
class PairCliTests(VoiceCase):
    def test_menu_and_cli_create_the_same_pinned_device_pairing(self):
        from contextlib import redirect_stdout
        from io import StringIO

        output = StringIO()
        with patch.object(main, "VOICE_DIR", self.voice_dir), \
                patch.object(main.service, "launchd_status", return_value={"loaded": False}), \
                patch.object(main, "_lan_addrs", return_value=[]), \
                patch("sys.argv", ["main", "--pair", "--voice-json"]), redirect_stdout(output):
            main.main()
        pair = json.loads(output.getvalue())
        self.assertEqual(pair["fingerprint"], cert_fingerprint())
        self.assertNotIn('"code"', (self.voice_dir / "pair.json").read_text())
        self.assertTrue(DeviceManager().pair(pair["code"], _key()[1]))
        self.assertFalse(dev.pairing_active())


@requires_voice
class WavTests(unittest.TestCase):
    def test_wav_header_and_limits(self):
        self.assertIsNone(validate_wav(_wav(60)))
        for bad in (b"", b"RIFF", _wav(61), _wav(1, channels=2), _wav(1, rate=44100), _wav(1, width=1)):
            with self.subTest(size=len(bad)), self.assertRaises(ReplyError):
                validate_wav(bad)


if __name__ == "__main__":
    unittest.main()
