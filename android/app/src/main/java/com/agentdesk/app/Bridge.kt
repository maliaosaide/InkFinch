package com.agentdesk.app

import org.json.JSONObject
import java.util.UUID

/** 页面发给原生层的一条指令。type 之外的字段按指令取用。 */
data class BridgeMessage(val type: String, val json: JSONObject) {
    val rowId get() = json.optString("rowId")
    val captureId get() = json.optString("captureId")
    val messageId get() = json.optString("messageId")
}

/** 页面消息解析失败时带上原因，调用方决定是否回一条提示。 */
class BridgeError(message: String) : Exception(message)

/**
 * 看板与原生层之间唯一的入口。只认这里列出的动作和字段；其余一律丢弃。
 * 消息只来自应用自有来源的主框架（见 MainActivity 的 addWebMessageListener）。
 */
object Bridge {
    val TYPES = setOf("ready", "settings", "select", "start", "stop", "cancel", "send", "check", "discard")

    fun parse(raw: String): BridgeMessage {
        val json = try {
            JSONObject(raw)
        } catch (e: Exception) {
            throw BridgeError("不是有效的消息")
        }
        val type = json.optString("type")
        if (type !in TYPES) throw BridgeError("不支持的操作")
        return BridgeMessage(type, json)
    }

    fun isUuid(value: String): Boolean = try {
        UUID.fromString(value).toString().equals(value, ignoreCase = true)
    } catch (e: Exception) {
        false
    }

    private val CONVERSATION = Regex("[0-9a-f]{32}")
    private val REPLY_REF = Regex("ref_[0-9a-f]{32}")

    /** 开始录音需要的四个目标字段都齐全，格式也与服务端一致。 */
    fun validTarget(m: BridgeMessage): Boolean =
        m.rowId.isNotBlank() &&
            CONVERSATION.matches(m.json.optString("conversationKey")) &&
            REPLY_REF.matches(m.json.optString("replyRef")) &&
            m.json.optString("turnRevision").length in 1..200

    /** 发送指令的消息 ID、正文与目标都有效。 */
    fun validSend(m: BridgeMessage): Boolean {
        val text = m.json.optString("text")
        return isUuid(m.messageId) && text.isNotBlank() && text.length in 1..20000 &&
            '\u0000' !in text && validTarget(m)
    }

    /** 当前快照里这一行仍可回复，且与录音时锁定的目标一致。 */
    fun targetMatches(row: JSONObject?, m: BridgeMessage): Boolean {
        val reply = row?.optJSONObject("reply") ?: return false
        return row.optString("id") == m.rowId &&
            row.optString("conversationKey") == m.json.optString("conversationKey") &&
            reply.optString("replyRef") == m.json.optString("replyRef") &&
            row.optString("turnRevision") == m.json.optString("turnRevision")
    }
}

