package com.agentdesk.app

import org.json.JSONObject

/**
 * 8100 上的看板长轮询。首次不带 after 立即取完整快照，之后带上 revision，
 * 服务端在内容变化或超时后回应；没有变化（204）不产生任何消息。
 *
 * [onSnapshot] 与 [onConnection] 在轮询线程调用，调用方自行切到主线程。
 * [onConnection] 的第二个参数是给用户看的原因，为空表示连接已恢复。
 */
class SecureBoard(
    private val api: SecureApi,
    private val onSnapshot: (JSONObject) -> Unit,
    private val onConnection: (online: Boolean, reason: String?) -> Unit,
) {
    @Volatile private var running = false
    // 每次启动加一。旧线程从网络调用返回后发现代数变了，就直接退出，不会与新线程并存。
    @Volatile private var generation = 0

    @Synchronized
    fun start() {
        if (running) return
        running = true
        val mine = ++generation
        Thread({ loop(mine) }, "inkfinch-board").also { it.start() }
    }

    @Synchronized
    fun stop() {
        running = false
        generation++
    }

    private fun loop(mine: Int) {
        var after: String? = null
        var online: Boolean? = null
        while (running && mine == generation) {
            try {
                val board = api.board(after)
                if (!running || mine != generation) return   // 停止后又启动过，本次结果归旧线程
                if (board != null) {
                    after = board.optString("revision").takeIf { it.isNotEmpty() }
                    onSnapshot(board)
                }
                if (online != true) {
                    online = true
                    onConnection(true, null)
                }
            } catch (e: Exception) {
                if (!running || mine != generation) return
                if (e is ApiError && e.code == 401) after = null   // 重新登录后取完整快照
                if (online != false) {
                    online = false
                    onConnection(false, reasonOf(e))
                }
                try {
                    Thread.sleep(5000)
                } catch (interrupted: InterruptedException) {
                    break
                }
            }
        }
    }
}

/** 只有需要重新核对的情况才提示配对，普通断网自动重试。 */
internal fun reasonOf(error: Throwable): String? = when ((error as? ApiError)?.code) {
    CERT_MISMATCH -> "证书变化 · 请重新配对"
    401 -> "授权失效 · 请重新配对"
    else -> null
}
