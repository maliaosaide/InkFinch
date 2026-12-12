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

    private var running = true
    private var thread: Thread? = null
    private val prevState = HashMap<String, String>()
    private val prevErr = HashMap<String, String>()

    companion object {
        private const val CH_STATUS = "agentdesk_status"
        // 通道设置创建后不可改，之前那版没开振动，只能换新 id 重建。
        private const val CH_ALERT = "agentdesk_alert2"
        private const val CH_ALERT_LEGACY = "agentdesk_alert"
        private const val SERVICE_ID = 1001
        private const val DEFAULT_POLL_SEC = 20
        private var nextId = 2000
    }

    override fun onCreate() {
        super.onCreate()
        createChannels()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val pi = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        val n = Notification.Builder(this, CH_STATUS)
            .setContentTitle("${getString(R.string.app_name)} 运行中")
            .setContentText("正在监视终端状态")
            .setSmallIcon(R.drawable.ic_notification)
            .setOngoing(true)
            .setContentIntent(pi)
            .build()
        startForeground(SERVICE_ID, n)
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
            var nextMs = DEFAULT_POLL_SEC * 1000L
            try {
                nextMs = pollOnce()
            } catch (_: Exception) {
            }
            Thread.sleep(nextMs)
        }
    }

    // 返回下一轮该等多久：间隔由服务端 /api.json 的 pollSec 决定，设置页可改。
    private fun pollOnce(): Long {
        val fallback = DEFAULT_POLL_SEC * 1000L
        val server = Prefs.server(this)
        val token = Prefs.token(this)
        if (server.isEmpty() || token.isEmpty()) return fallback
        val body = Net.get("${server.trimEnd('/')}/api.json?token=$token") ?: return fallback
        val json = JSONObject(body)
        val rows = json.optJSONArray("rows") ?: return fallback
        val nextMs = json.optInt("pollSec", DEFAULT_POLL_SEC).coerceIn(5, 120) * 1000L
        Log.d("InkFinch", "poll: ${rows.length()} rows, next in ${nextMs / 1000}s")
        for (i in 0 until rows.length()) {
            val r = rows.optJSONObject(i) ?: continue
            val key = "${r.optString("kind")}|${r.optString("tty")}|${r.optString("cwd")}|${r.optString("title")}"
            val state = r.optString("state")
            val err = r.optString("err")
            val before = prevState[key]
            if (before == "running" && state != "running") {
                alert("跑完了 · ${r.optString("title")}",
                    (r.optString("snippet").ifEmpty { "等你处理" }).take(120))
            }
            if (err.isNotEmpty() && err != prevErr[key]) {
                alert("出错 · ${r.optString("title")}", err.take(120), high = true)
            }
            prevState[key] = state
            prevErr[key] = err
        }
        return nextMs
    }

    private fun alert(title: String, text: String, high: Boolean = false) {
        val pi = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        val n = Notification.Builder(this, CH_ALERT)
            .setContentTitle(title)
            .setContentText(text)
            .setSmallIcon(if (high) android.R.drawable.stat_notify_error else R.drawable.ic_notification)
            .setStyle(Notification.BigTextStyle().bigText(text))
            .setAutoCancel(true)
            .setContentIntent(pi)
            .build()
        getSystemService(NotificationManager::class.java).notify(nextId++, n)
        Log.i("InkFinch", "notify: $title / ${text.take(60)}")
    }

    override fun onDestroy() {
        running = false
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null
}
