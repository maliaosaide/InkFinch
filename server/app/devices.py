"""语音回复的设备授权：限时配对、挑战签名、短期会话、撤销与 TLS 证书。

全部状态在 ~/.agentdesk/voice 下（0700，仅当前用户）。
由 Mac 本机的 --pair 开启一次性设备授权窗口。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from .config import load_devices, save_devices, voice_dir, voice_file

TLS_PORT = 8100
SESSION_TTL = 3600          # 短期会话授权，只在服务内存
CHALLENGE_TTL = 120
PAIR_TTL = 300
CERT_DAYS = 825


class AuthError(Exception):
    """status 用于 HTTP 响应，detail 是给用户看的简短中文。"""

    def __init__(self, detail: str, status: int = 401):
        super().__init__(detail)
        self.detail = detail
        self.status = status


def _atomic_write(path: Path, data: str | bytes):
    temp = path.with_name(f".{path.name}.{secrets.token_hex(6)}")
    try:
        temp.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
        temp.chmod(0o600)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _read_json(path: Path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _lan_ips():
    """首次生成证书时收集本机局域网地址。之后不因换网而换证书，指纹保持稳定。"""
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(ips)


def _cert_key(pem: bytes):
    cert, key = None, None
    for block in pem.split(b"-----END CERTIFICATE-----"):
        if b"-----BEGIN CERTIFICATE-----" in block:
            cert = x509.load_pem_x509_certificate(block + b"-----END CERTIFICATE-----")
    for block in pem.split(b"-----END PRIVATE KEY-----"):
        if b"-----BEGIN PRIVATE KEY-----" in block:
            key = serialization.load_pem_private_key(block + b"-----END PRIVATE KEY-----", password=None)
    return cert, key


def ensure_certificate():
    """生成自签证书，临近过期时才更新。返回 PEM 字节；指纹为整张叶子证书 DER 的 SHA-256。"""
    folder = voice_dir(create=True)
    cert_file = voice_file("tls.pem")
    pem = cert_file.read_bytes() if cert_file.exists() else b""
    if pem:
        try:
            cert, _ = _cert_key(pem)
            if cert.not_valid_after_utc > datetime.now(timezone.utc) + timedelta(days=30):
                return pem
        except (ValueError, x509.ExtensionNotFound, TypeError):
            pass  # 文件损坏或格式不对，下面重新生成
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "InkFinch")])
    now = datetime.now(timezone.utc)
    san = [x509.DNSName("localhost")]
    san += [x509.IPAddress(ipaddress.ip_address(ip)) for ip in {"127.0.0.1", "localhost", *_lan_ips()}
            if _is_ip(ip)]
    cert = (x509.CertificateBuilder()
            .subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=CERT_DAYS))
            .add_extension(x509.SubjectAlternativeName(san), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    pem = (key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())
           + cert.public_bytes(serialization.Encoding.PEM))
    _atomic_write(cert_file, pem)
    return pem


def _is_ip(value: str):
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def cert_fingerprint(pem: bytes | None = None):
    pem = pem if pem is not None else ensure_certificate()
    cert, _ = _cert_key(pem)
    return hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()[:16]


def _load_public_key(public_key_b64):
    try:
        key = serialization.load_der_public_key(base64.b64decode(public_key_b64, validate=True))
        if not isinstance(key, ec.EllipticCurvePublicKey) or key.curve.name != "secp256r1":
            raise ValueError
        return key
    except Exception:
        raise AuthError("设备公钥无效", 400) from None


def _verify(public_key_b64: str, signature_b64: str, message: str) -> bool:
    try:
        _load_public_key(public_key_b64).verify(
            base64.b64decode(signature_b64, validate=True), message.encode("utf-8"), ec.ECDSA(hashes.SHA256()))
        return True
    except Exception:
        return False


def _code_digest(code: str, salt: bytes):
    return hashlib.pbkdf2_hmac("sha256", code.encode(), salt, 50_000).hex()


def open_pair_window():
    """开启限时窗口。磁盘只存加盐摘要与尝试次数，明文只在 Mac 终端出现一次。"""
    voice_dir(create=True)
    code = f"{secrets.randbelow(1_000_000):06d}"
    salt = secrets.token_bytes(16)
    _atomic_write(voice_file("pair.json"), json.dumps({
        "digest": _code_digest(code, salt), "salt": salt.hex(),
        "expires": time.time() + PAIR_TTL, "tries": 0}))
    return code, time.time() + PAIR_TTL


def _pair_data():
    data = _read_json(voice_file("pair.json"))
    if not data or not data.get("digest") or not data.get("expires") or time.time() >= data["expires"]:
        return None
    return data


def redeem_pair_code(code):
    """核对六位码，返回 True 表示窗口可用且码正确。失败返回简短原因。"""
    data = _pair_data()
    if not data or not data.get("digest"):
        raise AuthError("配对窗口未开启或已过期", 403)
    if data.get("tries", 0) >= 5:
        raise AuthError("尝试次数过多，请在 Mac 重新开启配对", 403)
    if not isinstance(code, str) or not hmac.compare_digest(
            _code_digest(code.strip(), bytes.fromhex(data["salt"])), data["digest"]):
        data["tries"] = data.get("tries", 0) + 1
        _atomic_write(voice_file("pair.json"), json.dumps(data))
        raise AuthError("配对码不正确", 403)
    return True


def close_pair_window():
    _atomic_write(voice_file("pair.json"), json.dumps({"digest": None, "expires": 0}))


def pairing_active():
    return _pair_data() is not None


class DeviceManager:
    """已配对设备与短期会话。磁盘只保存公钥与能力，会话只在内存。"""

    def __init__(self):
        self._lock = threading.RLock()
        self._sessions = {}       # token -> (deviceId, expires)
        self._challenges = {}     # deviceId -> (challenge, expires)

    def pair(self, code: str, public_key_b64: str):
        """核对六位码后登记设备公钥。窗口成功一次即关闭。"""
        key = _load_public_key(public_key_b64)
        with self._lock:
            redeem_pair_code(code)
            spki = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
            devices = load_devices()
            fp = hashlib.sha256(spki).hexdigest()
            existing = next((d for d in devices["devices"].values()
                             if d.get("fp") == fp and not d.get("revoked")), None)
            if existing:
                device_id = existing["id"]
            else:
                device_id = "dev_" + secrets.token_hex(8)
                devices["devices"][device_id] = {
                    "id": device_id, "fp": fp, "publicKey": base64.b64encode(spki).decode(),
                    "name": f"设备 {len(devices['devices']) + 1}",
                    "capabilities": ["transcribe", "send"],
                    "createdAt": int(time.time() * 1000), "revoked": False}
                save_devices(devices)
            close_pair_window()
            self._sessions = {t: s for t, s in self._sessions.items() if s[0] != device_id}
            return device_id

    def revoke(self, device_id: str):
        """撤销后旧会话立即失效；同一把密钥重新配对会得到新的设备身份。"""
        with self._lock:
            devices = load_devices()
            device = devices["devices"].get(device_id) if isinstance(device_id, str) else None
            if not device or device.get("revoked"):
                return False
            device["revoked"] = True
            device["revokedAt"] = int(time.time() * 1000)
            save_devices(devices)
            self._sessions = {t: s for t, s in self._sessions.items() if s[0] != device_id}
            self._challenges.pop(device_id, None)
            return True

    def list_devices(self):
        return [{"id": d["id"], "name": d["name"], "revoked": bool(d.get("revoked")),
                 "createdAt": d.get("createdAt", 0)}
                for d in load_devices()["devices"].values()]

    # ---- 挑战签名换短期会话

    def challenge(self, device_id):
        with self._lock:
            self._device(device_id)
            challenge = secrets.token_urlsafe(32)
            self._challenges[device_id] = (challenge, time.time() + CHALLENGE_TTL)
            return challenge

    def auth(self, device_id, signature_b64: str):
        with self._lock:
            device = self._device(device_id)
            challenge, expires = self._challenges.pop(device_id, ("", 0))
            if not challenge or time.time() >= expires:
                raise AuthError("挑战已过期，请重新获取", 403)
            if not _verify(device["publicKey"], signature_b64, challenge):
                raise AuthError("设备签名无效", 403)
            token = "ifs_" + secrets.token_urlsafe(32)
            self._sessions[token] = (device_id, time.time() + SESSION_TTL)
            return token, SESSION_TTL

    def authenticate(self, token):
        """bearer -> 设备记录。会话过期、设备撤销、记录缺失都按未授权处理。"""
        with self._lock:
            session = self._sessions.get(token) if isinstance(token, str) else None
            if not session:
                raise AuthError("设备未授权", 401)
            device_id, expires = session
            if time.time() >= expires:
                del self._sessions[token]
                raise AuthError("登录已过期，请重新验证", 401)
            devices = load_devices()["devices"]
            device = devices.get(device_id)
            if not device or device.get("revoked"):
                del self._sessions[token]
                raise AuthError("设备已撤销", 401)
            return device

    def _device(self, device_id):
        device = load_devices()["devices"].get(device_id) if isinstance(device_id, str) else None
        if not device or device.get("revoked"):
            raise AuthError("设备未授权", 401)
        return device

