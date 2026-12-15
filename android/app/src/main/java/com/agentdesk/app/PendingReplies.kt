package com.agentdesk.app

import android.content.Context
import android.content.SharedPreferences
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import org.json.JSONObject
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * 已提交但结果不明的消息。正文经 Android Keystore 的 AES-GCM 加密后存入私有偏好，
 * 进程被杀后据此恢复成只读草稿，用原来的 messageId 查询结果，绝不重发。
 *
 * 每条记录的存储键由 Mac 证书、设备身份和会话组成，所以换 Mac 或重新配对后读不到旧记录。
 * 解除配对或换 Mac 时由 [wipe] 清空记录并作废密钥。
 */
internal class PendingReplies(
    private val prefs: SharedPreferences,
    private val key: () -> SecretKey,
) {

    companion object {
        private const val NAME = "voice_pending"
        private const val ALIAS = "inkfinch.voice.pending"
        private const val TRANSFORM = "AES/GCM/NoPadding"
        private const val IV_BYTES = 12

        fun of(ctx: Context) =
            PendingReplies(ctx.getSharedPreferences(NAME, Context.MODE_PRIVATE)) { pendingKey() }

        /** 清空全部记录并作废密钥。用户解除配对或换了一台 Mac 时调用。 */
        fun wipe(ctx: Context) {
            ctx.getSharedPreferences(NAME, Context.MODE_PRIVATE).edit().clear().commit()
            keyStore().deleteEntry(ALIAS)
        }

        private fun keyStore(): KeyStore =
            KeyStore.getInstance("AndroidKeyStore").apply { load(null) }

        private fun pendingKey(): SecretKey {
            val store = keyStore()
            (store.getKey(ALIAS, null) as? SecretKey)?.let { return it }
            val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
            generator.init(
                KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                    .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                    .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                    .setKeySize(256)
                    .build()
            )
            return generator.generateKey()
        }

        /** Mac、设备身份与会话三者一起，换 Mac 或重新配对后读不到旧记录。 */
        fun storageKey(host: String, deviceId: String, conversationKey: String): String =
            host + "|" + deviceId + "|" + conversationKey
    }

    /** 写入一条记录。正文在交给偏好之前已经加密。 */
    fun put(host: String, deviceId: String, record: JSONObject): Boolean {
        val cipher = Cipher.getInstance(TRANSFORM)
        cipher.init(Cipher.ENCRYPT_MODE, key())
        val sealed = cipher.doFinal(record.toString().toByteArray(Charsets.UTF_8))
        return prefs.edit()
            .putString(
                storageKey(host, deviceId, record.optString("conversationKey")),
                java.util.Base64.getEncoder().encodeToString(cipher.iv + sealed),
            )
            .commit()
    }

    /** 这台 Mac、这个设备身份下的全部记录。解不开的条目被丢弃。 */
    fun all(host: String, deviceId: String): List<JSONObject> {
        val prefix = host + "|" + deviceId + "|"
        val out = mutableListOf<JSONObject>()
        val broken = mutableListOf<String>()
        for ((name, value) in prefs.all) {
            if (!name.startsWith(prefix) || value !is String) continue
            val record = open(value)
            if (record == null) broken += name else out += record
        }
        if (broken.isNotEmpty()) {
            val edit = prefs.edit()
            broken.forEach(edit::remove)
            edit.commit()
        }
        return out
    }

    fun remove(host: String, deviceId: String, conversationKey: String) {
        prefs.edit().remove(storageKey(host, deviceId, conversationKey)).commit()
    }

    private fun open(typed: String): JSONObject? = try {
        val blob = java.util.Base64.getDecoder().decode(typed)
        require(blob.size > IV_BYTES)
        val cipher = Cipher.getInstance(TRANSFORM)
        cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, blob, 0, IV_BYTES))
        JSONObject(String(cipher.doFinal(blob, IV_BYTES, blob.size - IV_BYTES), Charsets.UTF_8))
    } catch (e: Exception) {
        null
    }
}

