package com.agentdesk.app

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.security.MessageDigest

class BridgeTest {
    private val conversation = "a".repeat(32)
    private val replyRef = "ref_" + "b".repeat(32)
    private val capture = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"
    private val message = "3f2504e0-4f89-41d3-9a0c-0305e82c3302"

    private fun target(rowId: String = "row-1") = JSONObject()
        .put("type", "send").put("rowId", rowId)
        .put("conversationKey", conversation).put("replyRef", replyRef)
        .put("turnRevision", "t-1").put("messageId", message).put("text", "继续")

    private fun snapshotRow(canRecord: Boolean = true, canSend: Boolean = true) = JSONObject()
        .put("id", "row-1").put("conversationKey", conversation).put("turnRevision", "t-1")
        .put("state", "idle")
        .put("reply", JSONObject().put("canRecord", canRecord).put("canSend", canSend).put("replyRef", replyRef))

    @Test fun parsesEverySupportedAction() {
        for (type in listOf("ready", "settings", "select", "start", "stop", "cancel", "send", "check")) {
            assertEquals(type, Bridge.parse("""{"type":"$type"}""").type)
        }
    }

    @Test fun rejectsUnknownActionsAndMalformedJson() {
        assertThrows(BridgeError::class.java) { Bridge.parse("""{"type":"exec"}""") }
        assertThrows(BridgeError::class.java) { Bridge.parse("not json") }
        assertThrows(BridgeError::class.java) { Bridge.parse("""{"type":123}""") }
    }

    @Test fun uuidMustBeWellFormed() {
        assertTrue(Bridge.isUuid(capture))
        assertTrue(Bridge.isUuid(capture.uppercase()))
        assertFalse(Bridge.isUuid("id-abc-def"))
        assertFalse(Bridge.isUuid(""))
        assertFalse(Bridge.isUuid("3f2504e0-4f89-41d3-9a0c"))
    }

    @Test fun sendRequiresServerShapedTargetAndMessage() {
        assertTrue(Bridge.validSend(Bridge.parse(target().toString())))
        val bad = listOf(
            target().put("conversationKey", "short"),
            target().put("conversationKey", "z".repeat(32)),
            target().put("replyRef", "binding-1"),
            target().put("replyRef", "ref_" + "c".repeat(31)),
            target().put("turnRevision", ""),
            target().put("turnRevision", "x".repeat(201)),
            target().put("messageId", "1-2-3-4-5"),
            target().put("text", "   "),
            target().put("text", "a\u0000b"),
        )
        for (json in bad) {
            assertFalse(json.toString(), Bridge.validSend(Bridge.parse(json.toString())))
        }
    }

    @Test fun targetMustMatchTheRowTheUserSaw() {
        val row = snapshotRow()
        assertTrue(Bridge.targetMatches(row, Bridge.parse(target().toString())))

        // 同名会话、/clear 后的行 ID 复用：真实会话或回合变了就必须拒绝。
        assertFalse(Bridge.targetMatches(snapshotRow().put("conversationKey", "c".repeat(32)),
            Bridge.parse(target().toString())))
        assertFalse(Bridge.targetMatches(snapshotRow().put("turnRevision", "t-2"),
            Bridge.parse(target().toString())))
        assertFalse(Bridge.targetMatches(snapshotRow().put("id", "row-2"),
            Bridge.parse(target().toString())))
        assertFalse(Bridge.targetMatches(null, Bridge.parse(target().toString())))
    }

    @Test fun fingerprintIsFirstSixteenHexOfLeafDerSha256() {
        val der = ByteArray(64) { it.toByte() }
        val full = MessageDigest.getInstance("SHA-256").digest(der)
            .joinToString("") { "%02x".format(it) }
        assertEquals(16, PinnedTls.fingerprint(der).length)
        assertEquals(full.substring(0, 16), PinnedTls.fingerprint(der))
    }

    @Test fun acceptsOnlyMacHostsAndTheSecureDevicePort() {
        assertEquals("192.168.1.8", PinnedTls.parseHost("192.168.1.8"))
        assertEquals("mac.local", PinnedTls.parseHost("https://mac.local:8100/"))
        for (invalid in listOf("http://mac.local:8099", "mac.local:8099", "host/path", "not a url")) {
            assertEquals("", PinnedTls.parseHost(invalid))
        }
    }

    @Test fun serverRejectionKeepsTheDraftRecoverableButLostConnectionDoesNot() {
        assertEquals("rejected" to "回合已变化，请重新核对", failureStatus(ApiError(409, "回合已变化，请重新核对")))
        assertEquals("rejected", failureStatus(ApiError(422, "消息内容无效")).first)
        assertEquals("rejected", failureStatus(ApiError(429, "上一条消息还在处理")).first)
        // 证书不匹配时请求根本没发出去：确定未送达，草稿保留，不能当成结果不明。
        val cert = failureStatus(ApiError(CERT_MISMATCH, "Mac 的证书与配对时不一致"))
        assertEquals("rejected", cert.first)
        assertTrue(cert.second.contains("证书"))

        // 连接中断、超时、服务端故障：不知道有没有送达，只能查询，绝不能当成拒绝后重发。
        for (error in listOf(ApiError(0, "连不上 Mac 的语音服务"), ApiError(503, "识别失败"),
            java.io.IOException("timeout"), RuntimeException("unexpected"))) {
            val (status, reason) = failureStatus(error)
            assertEquals(error.toString(), "unknown", status)
            assertTrue(reason.contains("核对"))
        }
    }

    @Test fun receiptPollingStartsFastThenBacksOffAndStopsGrowing() {
        assertEquals(listOf(300L, 600L, 1200L, 2000L, 2000L), (1..5).map { receiptDelayMs(it) })
        assertEquals(2000L, receiptDelayMs(10))
    }
}
