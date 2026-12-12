package com.agentdesk.app

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.view.View
import android.view.ViewGroup
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebSettings
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import androidx.appcompat.app.AppCompatActivity
import android.widget.TextView
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat

class MainActivity : AppCompatActivity() {

    private var web: WebView? = null
    private var errorPanel: View? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (Prefs.server(this).isEmpty() || Prefs.token(this).isEmpty()) {
            startActivity(Intent(this, PairingActivity::class.java))
            finish()
            return
        }
        askNotificationPermission()

        val root = FrameLayout(this)
        val w = WebView(this)
        w.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            cacheMode = WebSettings.LOAD_NO_CACHE
            useWideViewPort = true
            loadWithOverviewMode = true
            // 服务端据此识别"这是手机 App"，把服务端控制台藏起来（只在 Mac 上用）。
            userAgentString = userAgentString + " AgentDeskApp/0.4"
        }
        // 页面里的自定义 scheme：设置页改服务器地址 / 打开原生配对页。
        w.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView?, req: WebResourceRequest?): Boolean {
                val url = req?.url?.toString() ?: return false
                if (!url.startsWith("agentdesk://")) return false
                handleScheme(url)
                return true
            }

            override fun onPageFinished(view: WebView?, url: String?) {
                errorPanel?.visibility = View.GONE
            }

            override fun onReceivedError(view: WebView?, req: WebResourceRequest?, err: WebResourceError?) {
                if (req?.isForMainFrame != true) return
                errorPanel?.visibility = View.VISIBLE
            }
        }
        root.addView(w, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        errorPanel = buildErrorPanel().also {
            it.visibility = View.GONE
            root.addView(it, FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        }
        web = w
        setContentView(root)
        w.loadUrl(pageUrl())
        ContextCompat.startForegroundService(this, Intent(this, PollService::class.java))
    }

    private fun pageUrl(): String =
        "${Prefs.server(this).trimEnd('/')}/?token=${Prefs.token(this)}"

    private fun handleScheme(url: String) {
        when {
            url.startsWith("agentdesk://pair") ->
                startActivity(Intent(this, PairingActivity::class.java))
            url.startsWith("agentdesk://server") -> {
                val addr = Uri.parse(url).getQueryParameter("addr")
                    ?.trim()?.trimEnd('/').orEmpty()
                if (addr.startsWith("http://") || addr.startsWith("https://")) changeServer(addr)
            }
            url.startsWith("agentdesk://settings") ->
                startActivity(Intent(this, PairingActivity::class.java))
        }
    }

    /** 改服务器地址：先拿原 token 试新地址（可能只是 IP 变了），不行就清 token 去配对。 */
    private fun changeServer(addr: String) {
        val token = Prefs.token(this)
        Prefs.save(this, addr, token)
        Thread {
            val ok = Net.get("$addr/api.json?token=$token", 6000) != null
            runOnUiThread {
                if (ok) {
                    web?.loadUrl(pageUrl())
                } else {
                    Prefs.save(this, addr, "")
                    startActivity(Intent(this, PairingActivity::class.java))
                }
            }
        }.start()
    }

    private fun buildErrorPanel(): View {
        val pad = (24 * resources.displayMetrics.density).toInt()
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad, pad, pad)
            setBackgroundColor(0xFFFFFFFF.toInt())
        }
        box.addView(TextView(this).apply { text = "连不上服务器"; textSize = 22f })
        box.addView(TextView(this).apply {
            text = Prefs.server(this@MainActivity)
            textSize = 15f
            setPadding(0, pad / 2, 0, pad / 2)
        })
        box.addView(Button(this).apply {
            text = "重新配对"
            setOnClickListener { startActivity(Intent(this@MainActivity, PairingActivity::class.java)) }
        })
        box.addView(Button(this).apply {
            text = "重试"
            setOnClickListener { web?.reload() }
        })
        return box
    }

    private fun askNotificationPermission() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS)
            != PackageManager.PERMISSION_GRANTED
        ) {
            ActivityCompat.requestPermissions(this, arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        }
    }

    override fun onResume() {
        super.onResume()
        val server = Prefs.server(this)
        val token = Prefs.token(this)
        if (server.isEmpty() || token.isEmpty()) {
            startActivity(Intent(this, PairingActivity::class.java))
            return
        }
        web?.loadUrl(pageUrl())
    }

    override fun onDestroy() {
        web?.destroy()
        super.onDestroy()
    }
}
