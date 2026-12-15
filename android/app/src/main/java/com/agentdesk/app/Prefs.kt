package com.agentdesk.app

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.Signature
import java.security.spec.ECGenParameterSpec

/** 设备配对的本地状态。证书与设备身份只在用户核对指纹并配对成功后写入。 */
object Prefs {
    private const val NAME = "voice"

    fun host(ctx: Context): String =
        prefs(ctx).getString("host", "") ?: ""

    fun deviceId(ctx: Context): String =
        prefs(ctx).getString("deviceId", "") ?: ""

    fun cert(ctx: Context): ByteArray? =
        prefs(ctx).getString("cert", null)?.let { Base64.decode(it, Base64.NO_WRAP) }

    /**
     * 用户是否明确同意把录音交给 DeepSeek 在云端识别。这是一项独立的授权，
     * 与 Mac 本地识别无关：本地识别下的任何确认都不能覆盖云端转写。
     * 同意只对保存时那一组 Mac、设备身份和证书有效，其中任何一项变了都读作「未同意」。
     */
    fun cloudConsent(ctx: Context): Boolean {
        if (!paired(ctx)) return false
        return prefs(ctx).getString("deepseekConsent", null) == consentScope(ctx)
    }

    fun setCloudConsent(ctx: Context, agreed: Boolean) {
        prefs(ctx).edit()
            .apply { if (agreed) putString("deepseekConsent", consentScope(ctx)) else remove("deepseekConsent") }
            .apply()
    }

    /** 这项同意绑定的配对。换 Mac、换设备身份或换证书后，旧值自然对不上。 */
    private fun consentScope(ctx: Context): String =
        deviceId(ctx) + "|" + serverIdentity(ctx)

    // 用整张证书标识 Mac，局域网 IP 变化后仍可查询同一台 Mac 的在途消息。
    fun serverIdentity(ctx: Context): String = PinnedTls.sha256Hex(requireNotNull(cert(ctx)))

    fun save(ctx: Context, host: String, deviceId: String, cert: ByteArray) {
        // 换了一台 Mac 或换了设备身份：待确认消息属于旧配对，读不出来也不该留着。
        if (deviceId != deviceId(ctx) || !cert.contentEquals(cert(ctx))) PendingReplies.wipe(ctx)
        prefs(ctx).edit()
            .putString("host", host)
            .putString("deviceId", deviceId)
            .putString("cert", Base64.encodeToString(cert, Base64.NO_WRAP))
            .apply()
    }

    fun clear(ctx: Context) {
        prefs(ctx).edit().clear().apply()
        PendingReplies.wipe(ctx)
    }

    fun paired(ctx: Context): Boolean =
        host(ctx).isNotEmpty() && deviceId(ctx).isNotEmpty() && cert(ctx) != null

    private fun prefs(ctx: Context) =
        ctx.getSharedPreferences(NAME, Context.MODE_PRIVATE)
}

/**
 * AndroidKeystore 里的设备密钥。私钥不可导出；Mac 只保存公钥（base64 DER SPKI），
 * 每次会话用 SHA256withECDSA 对 Mac 发来的挑战签名。
 */
object DeviceKey {
    private const val ALIAS = "inkfinch.voice.device"
    private const val PROVIDER = "AndroidKeyStore"

    /** 返回 base64 编码的 DER SubjectPublicKeyInfo。密钥不存在时先创建。 */
    fun publicKeyBase64(): String =
        Base64.encodeToString(entry().certificate.publicKey.encoded, Base64.NO_WRAP)

    /** 对 UTF-8 的挑战做 SHA256withECDSA，返回 base64 编码的 DER 签名。 */
    fun sign(challenge: String): String {
        val signature = Signature.getInstance("SHA256withECDSA")
        signature.initSign(entry().privateKey)
        signature.update(challenge.toByteArray(Charsets.UTF_8))
        return Base64.encodeToString(signature.sign(), Base64.NO_WRAP)
    }

    fun delete() {
        keyStore().deleteEntry(ALIAS)
    }

    private fun entry(): KeyStore.PrivateKeyEntry {
        val store = keyStore()
        (store.getEntry(ALIAS, null) as? KeyStore.PrivateKeyEntry)?.let { return it }
        val generator = KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, PROVIDER)
        generator.initialize(
            KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_SIGN)
                .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
                .setDigests(KeyProperties.DIGEST_SHA256)
                .build()
        )
        generator.generateKeyPair()
        return store.getEntry(ALIAS, null) as KeyStore.PrivateKeyEntry
    }

    private fun keyStore(): KeyStore =
        KeyStore.getInstance(PROVIDER).apply { load(null) }
}
