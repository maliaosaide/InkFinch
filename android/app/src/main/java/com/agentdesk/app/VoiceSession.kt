package com.agentdesk.app

import android.os.Handler
import android.os.Looper
import org.json.JSONObject
import java.util.concurrent.Executors

/**
 * 语音回复在原生侧的全部状态：受信快照、在途录音、待确认消息。
 * 公开方法都在主线程调用；网络与采音在后台线程，结果经 [ui] 回到主线程。
 *
 * [grantMicrophone] 负责申请录音权限，返回 true 表示权限已具备。返回 false 时由 Activity 在
 * 用户答复后调用 [resumeStart]（同意）或 [abortStart]（拒绝）。
 * [grantCloudConsent] 只在识别引擎是 DeepSeek 时被问到：把录音交给云端需要一项独立的、
 * 明确的同意。Mac 本地识别只需要麦克风权限。
 */
internal class VoiceSession(
    private val api: SecureApi,
    private val emit: (JSONObject) -> Unit,
    private val grantMicrophone: (captureId: String) -> Boolean,
    private val grantCloudConsent: (captureId: String) -> Boolean,
    private val isForeground: () -> Boolean = { true },
    /** 已提交但结果不明的消息的加密存储；为空时重启后无法恢复。 */
    private val pending: PendingReplies? = null,
    private val host: String = "",
    private val deviceId: String = "",
) {
    private val ui = Handler(Looper.getMainLooper())
    private val io = Executors.newSingleThreadExecutor()

    @Volatile private var latest: JSONObject? = null
    private var rows: Map<String, JSONObject> = emptyMap()
    @Volatile private var online = true
    private var connectionIssue: String? = null

    /** 等待权限或说明确认的那条 start 指令。 */
    private var waitingStart: BridgeMessage? = null
    private var recorder: WavRecorder? = null
    private var activeCapture: String? = null
    /** 开始录音时锁定的识别引擎。录音期间 Mac 换了引擎，这段录音就不上传。 */
    private var frozenProvider: String? = null
    /** 正在上传的录音，取消时用它发 DELETE。 */
    private var uploading: String? = null
    /** 已经交给网络线程、还没有最终回执的 messageId。 */
    private val sending = mutableSetOf<String>()
    /** messageId → 会话。清掉加密记录时要靠它找到存储键。 */
    private val conversations = HashMap<String, String>()
    /** 等待下次回执查询的消息；页面销毁时一并取消。 */
    private val receiptPolls = HashMap<String, Runnable>()
    private var closed = false

    var onSettings: (() -> Unit)? = null

    fun close() {
        closed = true
        cancelActive(includeWaiting = true)
        receiptPolls.values.forEach(ui::removeCallbacks)
        receiptPolls.clear()
        sending.clear()
        io.shutdownNow()
    }

    // ---- 快照与连接

    /** 网络线程：保存新快照。页面已就绪时由调用方在主线程调用 [pushSnapshot]。 */
    fun acceptSnapshot(board: JSONObject) {
        val byId = LinkedHashMap<String, JSONObject>()
        board.optJSONArray("rows")?.let { array ->
            for (i in 0 until array.length()) {
                val row = array.optJSONObject(i) ?: continue
                val id = row.optString("id")
                if (id.isNotBlank()) byId[id] = row
            }
        }
        latest = board
        rows = byId
    }

    val revision: String? get() = latest?.optString("revision")?.takeIf { it.isNotEmpty() }

    /** 主线程：把最新快照交给页面。 */
    fun pushSnapshot() {
        val board = latest ?: return
        emit(JSONObject(board.toString()).put("type", "snapshot"))
        restorePending()
    }

    /**
     * 把已提交但结果不明的消息交给页面。进程重启后页面里没有它，靠这里恢复成只读草稿；
     * 只在同一真实会话仍在快照里时交出。页面只在自己的任务还是「阅读」状态时接收，
     * 内存里已有草稿或已经恢复过都会忽略，所以每次快照都可以重新交。
     * 记录保留到回执确定或用户明确丢弃。
     */
    private fun restorePending() {
        val store = pending ?: return
        for (record in store.all(host, deviceId)) {
            val id = record.optString("messageId")
            if (id in sending) continue
            val row = rows[record.optString("rowId")] ?: continue
            if (row.optString("conversationKey") != record.optString("conversationKey")) continue
            conversations[id] = record.optString("conversationKey")
            emit(JSONObject(record.toString()).put("type", "restorePending"))
        }
    }

    /**
     * 连接状态变化。[reason] 是需要用户处理的原因，例如 Mac 的证书变了；
     * 为空时由页面显示通用的离线提示。
     */
    fun onConnection(connected: Boolean, reason: String? = null) {
        if (online == connected && reason == connectionIssue) return
        online = connected
        connectionIssue = reason
        pushConnection()
    }

    private fun pushConnection() {
        emit(JSONObject().put("type", "connection").put("online", online)
            .put("message", connectionIssue ?: JSONObject.NULL))
    }

    // ---- 页面指令

    fun handle(raw: String) {
        if (closed) return
        val message = try {
            Bridge.parse(raw)
        } catch (e: BridgeError) {
            return
        }
        when (message.type) {
            "ready" -> {
                pushSnapshot()
                if (!online) pushConnection()
            }
            "settings" -> onSettings?.invoke()
            "select" -> cancelAll()
            "start" -> start(message)
            "stop" -> if (activeCapture == message.captureId) recorder?.stop()
            "cancel" -> cancel(message.captureId)
            "send" -> send(message)
            "check" -> check(message)
            "discard" -> discard(message)
        }
    }

    // ---- 录音

    fun start(message: BridgeMessage) {
        val captureId = message.captureId
        if (!Bridge.isUuid(captureId)) return
        if (activeCapture != null || waitingStart != null) {
            captureError(captureId, "上一段录音还没有结束")
            return
        }
        val blocked = startBlocked(message)
        if (blocked != null) {
            captureError(captureId, blocked)
            return
        }
        waitingStart = message
        continueStart(message)
    }

    /** 目标、能力或连接状态不允许开始录音时返回原因，否则返回 null。 */
    private fun startBlocked(message: BridgeMessage): String? {
        val row = rows[message.rowId]
        return when {
            !Bridge.targetMatches(row, message) -> "目标已变化，请重新核对后再录音"
            row?.optJSONObject("reply")?.optBoolean("canRecord") != true -> "该会话暂时不能语音回复"
            !online -> "已离线，连接 Mac 后再录音"
            else -> null
        }
    }

    /**
     * 权限或说明已确认，继续等待中的那条 start。系统对话框可能挡了很久，
     * Mac 上的回合也许已经变了，所以重新核对一次目标再开麦克风。
     */
    fun resumeStart(captureId: String) {
        val message = waitingStart ?: return
        if (message.captureId != captureId) return
        val blocked = startBlocked(message)
        if (blocked != null) {
            waitingStart = null
            captureError(captureId, blocked)
            return
        }
        continueStart(message)
    }

    /** 用户拒绝了权限或说明。 */
    fun abortStart(captureId: String, reason: String) {
        val message = waitingStart ?: return
        if (message.captureId != captureId) return
        waitingStart = null
        captureError(captureId, reason)
    }

    private fun continueStart(message: BridgeMessage) {
        val captureId = message.captureId
        val provider = latest?.optString("provider")
        if (provider != "qwen" && provider != "deepseek") {
            waitingStart = null
            captureError(captureId, "Mac 没有可用的识别引擎")
            return
        }
        // 系统对话框期间可能已经退到后台。回到前台前不开麦克风，页面回到可重录状态。
        if (!isForeground()) {
            waitingStart = null
            frozenProvider = null
            captureError(captureId, "应用不在前台，请回到看板后重新录音")
            return
        }
        // 先确定这次录音用哪个引擎，再按它索取同意。之后上传只认这个值。
        frozenProvider = provider
        if (provider == "deepseek" && !grantCloudConsent(captureId)) return
        if (!grantMicrophone(captureId)) return
        waitingStart = null
        activeCapture = captureId
        recorder = WavRecorder(captureId, listener(captureId), isForeground).also { it.start() }
    }

    fun cancel(captureId: String) {
        if (waitingStart?.captureId == captureId) {
            waitingStart = null
            emit(JSONObject().put("type", "cancelled").put("captureId", captureId))
        }
        if (activeCapture == captureId) finishCapture("cancelled")
    }

    /**
     * 页面隐藏、锁屏或切换会话。在途录音作废，正在转写的请求取消。
     * 等待权限的那条 start 默认保留：麦克风此时还没有打开，而系统权限对话框本身
     * 就会让 Activity 走一次 onPause。
     */
    fun cancelActive(includeWaiting: Boolean = false) {
        if (includeWaiting) waitingStart?.captureId?.let { cancel(it) }
        activeCapture?.let { finishCapture("cancelled") }
    }

    /** 用户明确换了会话：等待中的 start 也要作废，它锁定的目标已经不对了。 */
    fun cancelAll() = cancelActive(includeWaiting = true)

    private fun finishCapture(type: String) {
        val captureId = activeCapture ?: return
        recorder?.cancel()
        if (uploading == captureId) {
            uploading = null
            io.execute {
                try {
                    api.request("DELETE", "/v1/transcriptions/" + captureId)
                } catch (e: Exception) {
                    // 取消只是尽力而为；页面已回到可重录状态。
                }
            }
        }
        activeCapture = null
        recorder = null
        frozenProvider = null
        emit(JSONObject().put("type", type).put("captureId", captureId))
    }

    private fun captureError(captureId: String, reason: String) {
        emit(JSONObject().put("type", "captureError").put("captureId", captureId).put("message", reason))
    }

    private fun listener(captureId: String) = object : RecorderListener {
        override fun onStarted(id: String) {
            ui.post {
                if (activeCapture == id) emit(JSONObject().put("type", "recording").put("captureId", id))
            }
        }

        override fun onComplete(id: String, wav: ByteArray) {
            ui.post { transcribe(id, wav) }
        }

        override fun onError(id: String, message: String) {
            ui.post { if (activeCapture == id) failCapture(id, message) }
        }
    }

    private fun failCapture(captureId: String, reason: String) {
        activeCapture = null
        recorder = null
        frozenProvider = null
        captureError(captureId, reason)
    }

    private fun transcribe(captureId: String, wav: ByteArray) {
        if (activeCapture != captureId) return   // 已取消的录音不再产生结果
        recorder = null
        // 用户点录音时看到的是哪个引擎，就只发给那个引擎。Mac 中途换了引擎时放弃这次上传，
        // 由用户在新的引擎下重新录音并重新确认。
        val provider = frozenProvider
        if (provider == null || provider != latest?.optString("provider")) {
            failCapture(captureId, "Mac 更换了识别引擎，请重新录音")
            return
        }
        uploading = captureId
        emit(JSONObject().put("type", "transcribing").put("captureId", captureId))
        io.execute {
            val result = runCatching { JSONObject(api.upload(wav, captureId, provider)).getString("text") }
            ui.post {
                if (uploading == captureId) uploading = null
                // 取消之后到达的结果只能丢弃，页面已经不认这个 captureId。
                if (activeCapture != captureId) return@post
                activeCapture = null
                frozenProvider = null
                result.fold(
                    onSuccess = { text ->
                        emit(JSONObject().put("type", "transcript").put("captureId", captureId).put("text", text))
                    },
                    onFailure = { error ->
                        captureError(captureId, (error as? ApiError)?.message ?: "连不上 Mac 的语音服务")
                    },
                )
            }
        }
    }

    // ---- 发送与回执

    fun send(message: BridgeMessage) {
        if (!Bridge.validSend(message)) return
        val row = rows[message.rowId]
        val fresh = Bridge.targetMatches(row, message) &&
            row?.optJSONObject("reply")?.optBoolean("canSend") == true
        if (!fresh) {
            reject(message.messageId, "目标已变化，请重新核对后再发送")
            return
        }
        if (message.messageId in conversations) return
        if (message.json.getString("conversationKey") in conversations.values) {
            reject(message.messageId, "还有一条消息待确认，请先核对结果")
            return
        }
        val body = JSONObject()
            .put("conversationKey", message.json.optString("conversationKey"))
            .put("replyRef", message.json.optString("replyRef"))
            .put("turnRevision", message.json.optString("turnRevision"))
            .put("messageId", message.messageId)
            .put("text", message.json.optString("text"))
        // 先落盘再发。请求发出后进程被杀，重启时据此恢复成待确认草稿。
        val record = JSONObject(body.toString()).put("rowId", message.rowId)
        val store = pending
        if (store != null && !runCatching { store.put(host, deviceId, record) }.getOrDefault(false)) {
            reject(message.messageId, "无法保存待确认草稿，请检查手机存储后重试")
            return
        }
        sending += message.messageId
        conversations[message.messageId] = body.optString("conversationKey")
        io.execute {
            val outcome = runCatching { JSONObject(api.request("POST", "/v1/replies", body.toString())) }
            ui.post {
                if (closed) return@post
                // 服务端只返回 messageId/status/message，页面靠 type 分发。
                val receipt = outcome.fold(
                    onSuccess = { it },
                    onFailure = { error ->
                        val (status, reason) = failureStatus(error)
                        receiptOf(message.messageId, status, reason)
                    },
                ).put("type", "receipt")
                emitReceipt(receipt)
            }
        }
    }

    /** 用户明确丢弃一条结果不明的消息。发送还在途时忽略，由随后的回执收尾。 */
    fun discard(message: BridgeMessage) {
        val id = message.messageId
        if (!Bridge.isUuid(id) || id in sending) return
        forget(id)
    }

    /** 一条消息已有结果或被用户丢弃：去掉加密记录和它的查询任务。 */
    private fun forget(messageId: String) {
        receiptChecks.remove(messageId)
        receiptPolls.remove(messageId)?.let(ui::removeCallbacks)
        val conversation = conversations.remove(messageId)
        if (conversation != null) pending?.remove(host, deviceId, conversation)
    }

    fun check(message: BridgeMessage) {
        val id = message.messageId
        if (!Bridge.isUuid(id)) return
        queryReceipt(id)
    }

    /** 向服务端查询一次回执。结果仍在中途时由 [emitReceipt] 决定是否继续查询。 */
    private fun queryReceipt(messageId: String) {
        io.execute {
            val receipt = try {
                // 查询没有再次发送的副作用。服务端给的拒绝原因是内部代码，换成中文再交给页面。
                val reply = JSONObject(api.request("GET", "/v1/replies/" + messageId))
                receiptOf(
                    messageId, reply.optString("status"),
                    rejectionReason(reply.optString("status"), reply.optString("message")),
                )
            } catch (e: ApiError) {
                // 账本里没有这条消息，说明它从未到达 Mac：按明确拒绝处理，草稿可以重新核对后发送。
                if (e.code == 404) receiptOf(messageId, "rejected", "Mac 没有收到这条消息，请重新核对后发送")
                else receiptOf(messageId, "unknown", null)
            } catch (e: Exception) {
                receiptOf(messageId, "unknown", null)
            }
            ui.post { if (!closed) emitReceipt(receipt) }
        }
    }

    private fun reject(messageId: String, reason: String) {
        emitReceipt(receiptOf(messageId, "rejected", reason))
    }

    private fun receiptOf(messageId: String, status: String, message: String?): JSONObject =
        JSONObject().put("type", "receipt").put("messageId", messageId).put("status", status)
            .put("message", message ?: JSONObject.NULL)

    /** 每条消息已自动查询的次数。服务端没有回执推送，只能有上限地主动查询。 */
    private val receiptChecks = HashMap<String, Int>()

    private fun emitReceipt(receipt: JSONObject) {
        val id = receipt.optString("messageId")
        val status = receipt.optString("status")
        emit(receipt)
        when (status) {
            "confirmed", "rejected", "unknown" -> {
                // 有了最终结果，这条消息才算离开在途状态。结果不明时记录保留，
                // 等用户核对或丢弃；确认或拒绝后才删掉加密记录。
                sending -= id
                if (status != "unknown") forget(id)
                receiptChecks.remove(id)
                receiptPolls.remove(id)?.let(ui::removeCallbacks)
            }
            // accepted → claimed → confirmed 由插件推进。宿主通常在 10 秒内给回执，
            // 先查得密一些，再逐步放慢，最多 MAX_RECEIPT_CHECKS 次。
            "accepted", "claimed" -> {
                val count = (receiptChecks[id] ?: 0) + 1
                receiptChecks[id] = count
                if (count <= MAX_RECEIPT_CHECKS) {
                    val poll = Runnable { queryReceipt(id) }
                    receiptPolls[id] = poll
                    ui.postDelayed(poll, receiptDelayMs(count))
                } else {
                    emitReceipt(receiptOf(id, "unknown", "送达待确认，请核对结果"))
                }
            }
        }
    }
}

private const val MAX_RECEIPT_CHECKS = 10

/** 服务端账本里的拒绝原因。只认已知的几种，其余交给服务端给的说明或一句通用提示。 */
internal fun rejectionReason(status: String, note: String): String? {
    if (status != "rejected") return null
    return when (note) {
        "turn_changed" -> "会话已进入新回合，请先查看最新回复"
        "session_busy" -> "会话正在运行或等待输入，稍后再试"
        "target_gone" -> "目标会话已结束，请重新核对"
        "target_ambiguous" -> "同一会话出现在多个位置，请先在 Mac 上处理"
        "in_flight" -> "这个会话已有一条消息待确认，请先查询它"
        "" -> "发送被拒绝"
        else -> note.takeIf { it.matches(Regex("[\u4e00-\u9fff].*")) } ?: "发送被拒绝"
    }
}

/**
 * 提交失败时的回执状态和说明。服务端用 4xx 明确拒绝时草稿可以恢复；
 * 连接中断或 5xx 则结果不明，只能查询，不能重发。
 */
internal fun failureStatus(error: Throwable): Pair<String, String> = when {
    // 请求没有发出去，消息确定未送达。按拒绝处理，草稿保留，重新配对后可以再发。
    error is ApiError && error.code == CERT_MISMATCH ->
        "rejected" to (error.message ?: "Mac 的证书已变化")
    error is ApiError && error.code in 400..499 ->
        "rejected" to (error.message ?: "发送被拒绝")
    else -> "unknown" to "没有收到明确回执，请核对结果"
}

/** 第 1 次 300 ms，第 2 次 600 ms，第 3 次 1.2 s，之后保持 2 s。 */
internal fun receiptDelayMs(check: Int): Long = (300L shl (check - 1).coerceAtMost(3)).coerceAtMost(2000L)
