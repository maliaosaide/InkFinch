package com.agentdesk.app

import android.app.AlertDialog
import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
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
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import org.json.JSONObject

class MainActivity : AppCompatActivity() {

    companion object {
        const val EXTRA_SESSION = "sessionId"
        private const val REQUEST_MIC = 2
    }

    private var requestedSession: String? = null
    private var pageFailed = false
    private val retryPage = Runnable { web?.loadUrl(pageUrl()) }
    private var web: WebView? = null
    private var errorPanel: View? = null
    private var onBoard = false
    private val pendingPages = mutableListOf<Int>()

    private val secureOrigin = "https://appassets.androidplatform.net"
    private var session: VoiceSession? = null
    private var board: SecureBoard? = null
    /** 等待麦克风权限结果的那次录音。 */
    private var permissionCapture: String? = null
    /** 等待云端转写同意的那次录音。这两个对话框都会让 Activity 走一次 onStop。 */
    private var consentCapture: String? = null
    /** Activity 是否在前台。只有前台才允许采音。 */
    @Volatile private var foreground = false
    // 页面里引用的路径与 Mac 服务保持一致：/ 是看板，/static/<文件> 是脚本与样式。
    // 只认这几个打包进 APK 的文件，其它路径一律不加载。
    private val bundledPages = mapOf(
        "/" to "index.html",
        "/index.html" to "index.html",
        "/static/board.js" to "board.js",
        "/static/reply.js" to "reply.js",
        "/static/app.css" to "app.css",
        "/static/inkfinch.svg" to "inkfinch.svg",
    )

    private val pageDetailScript by lazy {
        resources.openRawResource(R.raw.page_detail).bufferedReader().use { it.readText() }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (!WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) {
            AlertDialog.Builder(this)
                .setMessage(R.string.webview_too_old)
                .setPositiveButton(R.string.done) { _, _ -> finish() }
                .setOnCancelListener { finish() }
                .show()
            return
        }
        val api = Net.client(this)
        if (api == null) {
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
            allowFileAccess = false
            allowContentAccess = false
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
        }
        w.webViewClient = object : WebViewClient() {
            // 设置由受限消息桥打开，页面不跳转到外部地址。
            override fun shouldOverrideUrlLoading(view: WebView?, req: WebResourceRequest?) = true

            override fun shouldInterceptRequest(view: WebView?, req: WebResourceRequest?): WebResourceResponse? {
                val uri = req?.url ?: return null
                // 安全模式下只放行应用自有来源里白名单内的文件。返回空响应而不是 null，
                // null 会让 WebView 继续向网络请求这个地址。
                val asset = if (uri.scheme == "https" && uri.host == "appassets.androidplatform.net") {
                    bundledPages[uri.path]
                } else {
                    null
                }
                val stream = if (asset != null) {
                    try {
                        assets.open(asset)
                    } catch (e: java.io.IOException) {
                        null
                    }
                } else {
                    null
                }
                val type = when {
                    asset == null -> "text/plain"
                    asset.endsWith(".html") -> "text/html"
                    asset.endsWith(".js") -> "application/javascript"
                    asset.endsWith(".css") -> "text/css"
                    else -> "image/svg+xml"
                }
                return WebResourceResponse(type, "UTF-8", stream ?: java.io.ByteArrayInputStream(ByteArray(0)))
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
        attachSecureBridge(w, api)
        requestedSession = intent.getStringExtra(EXTRA_SESSION)
        w.loadUrl(pageUrl())
        ContextCompat.startForegroundService(this, Intent(this, PollService::class.java))
    }

    /** 只向 APK 自带的看板主框架开放消息桥。 */
    private fun attachSecureBridge(w: WebView, api: SecureApi) {
        val send = send@{ message: JSONObject ->
            if (lifecycle.currentState == Lifecycle.State.DESTROYED) return@send
            w.evaluateJavascript("window.inkfinchReceive && window.inkfinchReceive($message)", null)
        }
        session = VoiceSession(
            api,
            send,
            grantMicrophone = { captureId -> askMicrophone(captureId) },
            grantCloudConsent = { captureId -> askCloudConsent(captureId) },
            isForeground = { foreground },
            pending = PendingReplies.of(this),
            host = Prefs.serverIdentity(this),
            deviceId = Prefs.deviceId(this),
        ).also { created ->
            created.onSettings = { startActivity(Intent(this, SettingsActivity::class.java)) }
        }
        WebViewCompat.addWebMessageListener(
            w, "InkFinchNative", setOf(secureOrigin),
        ) { _, message, sourceOrigin, isMainFrame, _ ->
            // 注册时已限定来源；这里再核对一次，只接受主框架的消息。
            if (!isMainFrame || sourceOrigin.toString() != secureOrigin) return@addWebMessageListener
            val raw = message.data ?: return@addWebMessageListener
            session?.handle(raw)
        }
        board = SecureBoard(
            api,
            onSnapshot = { snapshot -> runOnUiThread { session?.acceptSnapshot(snapshot); session?.pushSnapshot() } },
            onConnection = { online, reason -> runOnUiThread { session?.onConnection(online, reason) } },
        )
    }

    /** 麦克风权限只在用户点了麦克风之后申请。 */
    private fun askMicrophone(captureId: String): Boolean {
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) ==
            PackageManager.PERMISSION_GRANTED
        ) return true
        permissionCapture = captureId
        ActivityCompat.requestPermissions(this, arrayOf(Manifest.permission.RECORD_AUDIO), REQUEST_MIC)
        return false
    }

    /** 系统权限对话框或同意对话框正在等用户答复。 */
    private fun askingUser() = permissionCapture != null || consentCapture != null

    override fun onRequestPermissionsResult(
        requestCode: Int, permissions: Array<out String>, grantResults: IntArray,
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != REQUEST_MIC) return
        val captureId = permissionCapture ?: return
        if (grantResults.firstOrNull() != PackageManager.PERMISSION_GRANTED) {
            permissionCapture = null
            session?.abortStart(captureId, getString(R.string.mic_denied))
        } else if (foreground) {
            resumeGrantedCapture()
        }
    }

    // Android 可以先返回权限结果，再恢复 Activity。仅在两者都就绪后启动一次。
    private fun resumeGrantedCapture() {
        val captureId = permissionCapture ?: return
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) !=
            PackageManager.PERMISSION_GRANTED) return
        permissionCapture = null
        session?.resumeStart(captureId)
    }

    /**
     * 只在识别引擎是 DeepSeek 时调用。把录音交给云端需要一项独立的明确同意，
     * Mac 本地识别不经过这里。同意记到重新配对、撤销或用户在设置里关闭为止。
     */
    private fun askCloudConsent(captureId: String): Boolean {
        if (Prefs.cloudConsent(this)) return true
        consentCapture = captureId
        AlertDialog.Builder(this)
            .setTitle(R.string.cloud_consent_title)
            .setMessage(R.string.cloud_consent_body)
            .setPositiveButton(R.string.cloud_consent_agree) { _, _ ->
                consentCapture = null
                Prefs.setCloudConsent(this, true)
                session?.resumeStart(captureId)
            }
            .setNegativeButton(R.string.cloud_consent_decline) { _, _ ->
                consentCapture = null
                session?.abortStart(captureId, getString(R.string.cloud_consent_declined))
            }
            .setCancelable(false)
            .show()
        return false
    }

    private fun pageUrl() = "$secureOrigin/"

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
        // 系统权限对话框也会走到这里，所以只停掉已经在录或在转写的任务，
        // 等待授权的那条 start 留给 onStop 判断。已经转写出来的草稿由页面保留。
        foreground = false
        session?.cancelActive()
        board?.stop()
        super.onPause()
    }

    override fun onStop() {
        // 真正离开前台：等待授权的 start 也不再继续，避免回到前台时突然开始录音。
        // 等用户答复的系统对话框也会走到这里，那种情况保留等待中的 start，用户同意后
        // resumeStart 会按当时的快照重新核对目标再开麦克风。
        session?.cancelActive(includeWaiting = !askingUser())
        super.onStop()
    }

    private fun buildErrorPanel(): View {
        val pad = (24 * resources.displayMetrics.density).toInt()
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad, pad, pad)
            setBackgroundColor(0xFFFFFFFF.toInt())
        }
        box.addView(TextView(this).apply { text = getString(R.string.board_connect_failed); textSize = 22f })
        box.addView(TextView(this).apply {
            text = Prefs.host(this@MainActivity)
            textSize = 15f
            setPadding(0, pad / 2, 0, pad / 2)
        })
        box.addView(Button(this).apply {
            text = getString(R.string.board_reconnect)
            setOnClickListener { startActivity(Intent(this@MainActivity, PairingActivity::class.java)) }
        })
        box.addView(Button(this).apply {
            text = getString(R.string.board_retry)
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
        foreground = true
        resumeGrantedCapture()
        // 正常返回沿用当前 WebView，保留选中会话和阅读位置。
        if (pageFailed) retryPage.run()
        board?.start()
    }

    override fun onDestroy() {
        board?.stop()
        session?.close()
        web?.destroy()
        super.onDestroy()
    }
}
