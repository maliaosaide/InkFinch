package com.agentdesk.app

import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.SocketTimeoutException

class PairingActivity : AppCompatActivity() {

    companion object {
        const val EXTRA_SERVER = "server"
    }

    private lateinit var serverInput: EditText
    private lateinit var codeInput: EditText
    private lateinit var status: TextView
    private val ui = Handler(Looper.getMainLooper())

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val pad = (16 * resources.displayMetrics.density).toInt()
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad, pad, pad)
        }
        val fromSettings = Prefs.server(this).isNotEmpty()
        root.addView(TextView(this).apply {
            text = if (fromSettings) "重新连接" else "连接 Mac"
            textSize = 26f
            gravity = Gravity.START
        })
        root.addView(TextView(this).apply {
            text = "在 Mac 上打开 InkFinch 墨雀的设置页，点「开启配对」，\n或运行 ./venv/bin/python -m app.main --pair，\n获取六位配对码。"
            textSize = 15f
            setPadding(0, pad / 2, 0, pad)
        })
        serverInput = EditText(this).apply {
            hint = "http://<Mac 的局域网 IP>:8099"
            textSize = 18f
            if (fromSettings) setText(intent.getStringExtra(EXTRA_SERVER) ?: Prefs.server(this@PairingActivity))
        }
        root.addView(serverInput)
        root.addView(Button(this).apply {
            text = "扫描局域网"
            setOnClickListener { scan() }
        })
        codeInput = EditText(this).apply {
            hint = "六位配对码"
            textSize = 22f
        }
        root.addView(codeInput)
        root.addView(Button(this).apply {
            text = "配对"
            setOnClickListener { pair() }
        })
        status = TextView(this).apply {
            textSize = 16f
            setPadding(0, pad, 0, 0)
        }
        root.addView(status)
        root.addView(Button(this).apply {
            text = "返回"
            setOnClickListener { finish() }
        })
        setContentView(ScrollView(this).apply { addView(root) })
    }

    private fun scan() {
        status.text = "搜索中…"
        Thread {
            try {
                DatagramSocket().use { s ->
                    s.broadcast = true
                    val msg = "AGENTDESK?".toByteArray()
                    val buf = ByteArray(256)
                    val p = DatagramPacket(buf, buf.size)
                    // 广播会偶发丢包（AP 省电/过滤），多发几次再判失败。
                    var found = ""
                    for (attempt in 0 until 3) {
                        s.send(DatagramPacket(msg, msg.size, InetAddress.getByName("255.255.255.255"), 9999))
                        val deadline = System.currentTimeMillis() + 1500
                        while (System.currentTimeMillis() < deadline) {
                            s.soTimeout = (deadline - System.currentTimeMillis()).toInt().coerceAtLeast(100)
                            try {
                                s.receive(p)
                            } catch (_: SocketTimeoutException) {
                                break
                            }
                            val reply = String(p.data, 0, p.length)
                            val parts = reply.split(" ")
                            if (parts.size >= 3 && parts[0] == "AGENTDESK") {
                                found = "http://${p.address.hostAddress}:${parts[2]}"
                                break
                            }
                        }
                        if (found.isNotEmpty()) break
                    }
                    if (found.isNotEmpty()) ui.post {
                        serverInput.setText(found)
                        status.text = "找到：$found"
                    } else ui.post { status.text = "没找到，手动填地址" }
                }
            } catch (e: Exception) {
                ui.post { status.text = "没找到（${e.javaClass.simpleName}），手动填地址" }
            }
        }.start()
    }

    private fun pair() {
        val server = serverInput.text.toString().trim()
        val code = codeInput.text.toString().trim()
        if (server.isEmpty() || code.isEmpty()) {
            status.text = "地址和配对码都要填"
            return
        }
        status.text = "配对中…"
        Thread {
            val token = Net.pair(server, code)
            ui.post {
                if (isFinishing || isDestroyed) return@post
                if (token != null) {
                    Prefs.save(this, server, token)
                    status.text = "配对成功"
                    // CLEAR_TOP：主界面若已在栈里，会按新配置重建，不会叠两个实例。
                    startActivity(Intent(this, MainActivity::class.java)
                        .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP))
                    finish()
                } else {
                    status.text = "配对失败：码不对或已过期"
                }
            }
        }.start()
    }
}
