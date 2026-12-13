package com.agentdesk.app

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.view.KeyEvent
import android.view.View
import android.view.ViewGroup
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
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
import androidx.lifecycle.Lifecycle
import org.json.JSONObject

class MainActivity : AppCompatActivity() {

    companion object {
        const val EXTRA_SESSION = "sessionId"
    }

    private var requestedSession: String? = null
    private var pageFailed = false
    private val retryPage = Runnable { web?.loadUrl(pageUrl()) }
    private var web: WebView? = null
    private var errorPanel: View? = null
    private var onBoard = false
    private val pendingPages = mutableListOf<Int>()

    private val pageDetailScript by lazy {
        resources.openRawResource(R.raw.page_detail).bufferedReader().use { it.readText() }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (Prefs.server(this).isEmpty() || Prefs.token(this).isEmpty()) {
            startActivity(Intent(this, PairingActivity::class.java))
            finish()
            return
        }
        askNotificationPermission()

        val root = FrameLayout(this).apply { keepScreenOn = true }
        val w = WebView(this)
        w.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            cacheMode = WebSettings.LOAD_NO_CACHE
            useWideViewPort = true
            loadWithOverviewMode = true
            // 服务端据此识别"这是手机 App"，把服务端控制台藏起来（只在 Mac 上用）。
            userAgentString = userAgentString + " AgentDeskApp/0.5"
        }
        // 页面里的自定义 scheme：设置页改服务器地址 / 打开原生配对页。
        w.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView?, req: WebResourceRequest?): Boolean {
                val url = req?.url?.toString() ?: return false
                if (!url.startsWith("agentdesk://")) return false
                handleScheme(url)
                return true
            }

            override fun onPageStarted(view: WebView?, url: String?, favicon: Bitmap?) {
                view?.removeCallbacks(retryPage)
                pageFailed = false
                onBoard = false
            }

            override fun onPageFinished(view: WebView?, url: String?) {
                if (pageFailed) return
                errorPanel?.visibility = View.GONE
                onBoard = url == pageUrl()
                if (onBoard) openRequestedSession()
            }

            override fun onReceivedError(view: WebView?, req: WebResourceRequest?, err: WebResourceError?) {
                if (req?.isForMainFrame == true) showConnectionError()
            }

            override fun onReceivedHttpError(view: WebView?, req: WebResourceRequest?, res: WebResourceResponse?) {
                if (req?.isForMainFrame == true) showConnectionError()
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
        requestedSession = intent.getStringExtra(EXTRA_SESSION)
        w.loadUrl(pageUrl())
        ContextCompat.startForegroundService(this, Intent(this, PollService::class.java))
    }

    private fun pageUrl(): String =
        "${Prefs.server(this).trimEnd('/')}/?token=${Prefs.token(this)}"

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        requestedSession = intent.getStringExtra(EXTRA_SESSION) ?: return
        if (onBoard) openRequestedSession() else web?.loadUrl(pageUrl())
    }

    private fun openRequestedSession() {
        val id = requestedSession ?: return
        requestedSession = null
        web?.evaluateJavascript("window.openSession && window.openSession(${JSONObject.quote(id)})", null)
    }

    private fun showConnectionError() {
        pageFailed = true
        onBoard = false
        errorPanel?.visibility = View.VISIBLE
        web?.removeCallbacks(retryPage)
        if (lifecycle.currentState == Lifecycle.State.RESUMED) web?.postDelayed(retryPage, 5000)
    }

    private fun canPageDetail() = onBoard && hasWindowFocus() &&
        lifecycle.currentState == Lifecycle.State.RESUMED && errorPanel?.visibility == View.GONE

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        val direction = when (event.keyCode) {
            KeyEvent.KEYCODE_VOLUME_UP -> 1
            KeyEvent.KEYCODE_VOLUME_DOWN -> -1
            else -> return super.dispatchKeyEvent(event)
        }
        if (!canPageDetail()) return super.dispatchKeyEvent(event)
        if (event.action == KeyEvent.ACTION_DOWN) {
            pendingPages.add(direction)
            if (pendingPages.size == 1) web?.postOnAnimation(flushDetailPages)
        }
        // 松开时不再翻页；即使正文已经到头，也不让按键调节系统音量。
        return true
    }

    // 旋钮快转时每帧只更新一次。逐格处理边界，避免到顶后反转被抵消。
    private val flushDetailPages = Runnable {
        if (canPageDetail()) {
            web?.evaluateJavascript("($pageDetailScript)([${pendingPages.joinToString()}])", null)
        }
        pendingPages.clear()
    }

    override fun onPause() {
        web?.removeCallbacks(retryPage)
        web?.removeCallbacks(flushDetailPages)
        pendingPages.clear()
        super.onPause()
    }

    private fun handleScheme(url: String) {
        when {
            url.startsWith("agentdesk://pair") || url.startsWith("agentdesk://server") -> {
                val addr = Uri.parse(url).getQueryParameter("addr")
                    ?.trim()?.trimEnd('/').orEmpty()
                if (addr.startsWith("http://") || addr.startsWith("https://")) changeServer(addr)
                else startActivity(Intent(this, PairingActivity::class.java))
            }
            url.startsWith("agentdesk://settings") ->
                startActivity(Intent(this, PairingActivity::class.java))
        }
    }

    // 不把旧凭据发给新地址。只有 PairingActivity 配对成功才写入新配置。
    private fun changeServer(addr: String) {
        if (addr == Prefs.server(this).trimEnd('/')) {
            web?.loadUrl(pageUrl())
        } else {
            startActivity(Intent(this, PairingActivity::class.java)
                .putExtra(PairingActivity.EXTRA_SERVER, addr))
        }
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
        // 正常返回沿用当前 WebView，保留选中会话和阅读位置。
        if (pageFailed) retryPage.run()
    }

    override fun onDestroy() {
        web?.destroy()
        super.onDestroy()
    }
}
