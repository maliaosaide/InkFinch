package com.agentdesk.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.media.AudioAttributes
import android.media.RingtoneManager
import android.os.Build
import android.os.IBinder
import android.util.Log
import org.json.JSONObject

class PollService : Service() {

    @Volatile private var running = true
    private var thread: Thread? = null
    @Volatile private var connected = true
    private val turnAlerts = TurnAlerts()
    private var lastPoll = 0L

    companion object {
        private const val CH_STATUS = "agentdesk_status"
        // 通道设置创建后不可改，之前那版没开振动，只能换新 id 重建。
        private const val CH_ALERT = "agentdesk_alert2"
        private const val CH_ALERT_LEGACY = "agentdesk_alert"
        private const val SERVICE_ID = 1001
        private const val PROMPT_TAG = "inkfinch.prompt."
        private const val PROMPT_ID = 1002
        private const val DEFAULT_POLL_SEC = 20
        private var nextId = 2000
    }

    override fun onCreate() {
        super.onCreate()
        createChannels()
        // 服务重建时接管仍在通知栏的请求，既不重响，也能在处理后撤下。
        for (n in getSystemService(NotificationManager::class.java).activeNotifications) {
            val tag = n.tag ?: continue
            if (n.id == PROMPT_ID && tag.startsWith(PROMPT_TAG)) {
                turnAlerts.observePrompt(tag.removePrefix(PROMPT_TAG))
            }
        }
    }

    private fun boardIntent(requestCode: Int, sessionId: String? = null): PendingIntent {
        val intent = Intent(this, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
        if (sessionId != null) {
            // 服务重启后 requestCode 可能重用；不同会话的通知仍需指向各自的原会话。
            intent.action = "com.agentdesk.app.SESSION.$sessionId"
            intent.putExtra(MainActivity.EXTRA_SESSION, sessionId)
        }
        return PendingIntent.getActivity(this, requestCode, intent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
    }

    private fun statusNotification(): Notification = Notification.Builder(this, CH_STATUS)
        .setContentTitle("${getString(R.string.app_name)} 运行中")
        .setContentText(if (connected) "正在监视终端状态" else "连接中断，正在自动重试")
        .setSmallIcon(R.drawable.ic_notification)
        .setOngoing(true)
        .setContentIntent(boardIntent(0))
        .build()

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        startForeground(SERVICE_ID, statusNotification())
        if (thread == null) {
            thread = Thread { loop() }.also { it.start() }
        }
        return START_STICKY
    }

    private fun createChannels() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val mgr = getSystemService(NotificationManager::class.java)
            mgr.createNotificationChannel(
                NotificationChannel(CH_STATUS, "常驻状态", NotificationManager.IMPORTANCE_MIN)
            )
            // 墨水屏手机常被摆在一边，通知音量又可能被调成静音：振动才是可靠的"叫你一下"。
            val alert = NotificationChannel(CH_ALERT, "需要你", NotificationManager.IMPORTANCE_HIGH).apply {
                enableVibration(true)
                vibrationPattern = longArrayOf(0, 300, 180, 300)
                setSound(
                    RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION),
                    AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_NOTIFICATION)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                        .build()
                )
            }
            mgr.createNotificationChannel(alert)
            mgr.deleteNotificationChannel(CH_ALERT_LEGACY)
        }
    }

    private fun loop() {
        while (running) {
            val nextMs = try { pollOnce() } catch (_: Exception) { null }
            if (running && connected != (nextMs != null)) {
                connected = nextMs != null
                getSystemService(NotificationManager::class.java).notify(SERVICE_ID, statusNotification())
            }
            Thread.sleep(nextMs ?: DEFAULT_POLL_SEC * 1000L)
        }
    }

    // 返回下一轮该等多久：间隔由服务端 /api.json 的 pollSec 决定，设置页可改。
    private fun pollOnce(): Long? {
        val server = Prefs.server(this)
        val token = Prefs.token(this)
        if (server.isEmpty() || token.isEmpty()) return null
        val body = Net.get("${server.trimEnd('/')}/api.json?token=$token") ?: return null
        val json = JSONObject(body)
        val rows = json.optJSONArray("rows") ?: return null
        val nextMs = json.optInt("pollSec", DEFAULT_POLL_SEC).coerceIn(5, 120) * 1000L
        Log.d("InkFinch", "poll: ${rows.length()} rows, next in ${nextMs / 1000}s")
        val activePrompts = mutableSetOf<String>()
        for (i in 0 until rows.length()) {
            val r = rows.optJSONObject(i) ?: continue
            val id = r.getString("id")
            val waiting = r.optString("state") == "waiting"
            val prompt = r.optString("attentionId")
            if (waiting && prompt.isNotBlank()) {
                activePrompts.add(prompt)
                if (turnAlerts.observePrompt(prompt)) {
                    val action = when (r.optString("attentionKind")) {
                        "choice" -> "需要你选择"
                        "approval" -> "需要你确认"
                        else -> "需要你输入"
                    }
                    alert(id, "$action · ${r.optString("kind")}",
                        r.optString("title").ifBlank { "请回到原会话处理" }.take(120), false, prompt)
                }
            }
            // 等待用户时回合尚未结束，不能把它当成“跑完了”。
            val busy = waiting || r.optString("state") == "running"
            val err = r.optString("err")
            val turnId = r.optString("turnId")
            val notify = if (turnId.isNotEmpty()) {
                turnAlerts.record(id, turnId, busy, r.optLong("finishedAt"), lastPoll)
            } else {
                turnAlerts.recordState(id, busy, err)
            }
            if (!notify) continue
            val title = if (err.isEmpty()) "跑完了" else "出错"
            val text = err.ifEmpty { r.optString("snippet").ifEmpty { "等你处理" } }
            alert(id, "$title · ${r.optString("title")}", text.take(120), err.isNotEmpty())
        }
        // 只用完整、成功的轮询解除提醒。断网不能被当成“用户已回答”。
        val manager = getSystemService(NotificationManager::class.java)
        for (id in turnAlerts.resolvedPrompts(activePrompts)) {
            manager.cancel(PROMPT_TAG + id, PROMPT_ID)
        }
        lastPoll = json.optLong("serverTime")
        return nextMs
    }

    private fun alert(sessionId: String, title: String, text: String, high: Boolean, prompt: String? = null) {
        // PendingIntent 不按 extras 区分，不能让后一条通知覆盖前一条的会话。
        val notificationId = nextId++
        val pi = boardIntent(notificationId, sessionId)
        val n = Notification.Builder(this, CH_ALERT)
            .setContentTitle(title)
            .setContentText(text)
            .setSmallIcon(if (high) android.R.drawable.stat_notify_error else R.drawable.ic_notification)
            .setStyle(Notification.BigTextStyle().bigText(text))
            .setAutoCancel(true)
            .setContentIntent(pi)
            .build()
        val manager = getSystemService(NotificationManager::class.java)
        if (prompt != null) {
            manager.notify(PROMPT_TAG + prompt, PROMPT_ID, n)
            Log.i("InkFinch", "notify: prompt")
        } else {
            manager.notify(notificationId, n)
            Log.i("InkFinch", "notify: ${if (high) "error" else "done"}")
        }
    }

    override fun onDestroy() {
        running = false
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null
}
