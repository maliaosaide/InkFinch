package com.agentdesk.app

import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.InputFilter
import android.text.InputType
import android.view.Gravity
import android.view.ViewGroup
import android.view.View
import android.view.inputmethod.EditorInfo
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import java.util.concurrent.Executors

/** 一次配对绑定整张证书和设备身份，供看板、通知、录音与回复使用。 */
class PairingActivity : AppCompatActivity() {
    private lateinit var hostInput: EditText
    private lateinit var connect: Button
    private lateinit var scanButton: Button
    private lateinit var fingerprintView: TextView
    private lateinit var status: TextView
    private lateinit var codeInput: EditText
    private lateinit var submit: Button
    private val ui = Handler(Looper.getMainLooper())
    private val io = Executors.newSingleThreadExecutor()

    /** 正在核对指纹的那个 Mac 地址。改了输入框就作废，配对只认它。 */
    private var checkedHost = ""
    private var observed: ObservedCert? = null
    /** 每次握手加一。旧的握手结果回来时如果对不上，就不再更新界面。 */
    private var handshake = 0

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val suggestedHost = Prefs.host(this)
        val pad = (16 * resources.displayMetrics.density).toInt()
        val touch = (48 * resources.displayMetrics.density).toInt()
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad, pad, pad)
        }

        root.addView(TextView(this).apply {
            text = getString(R.string.pair_title)
            textSize = 26f
        })
        root.addView(TextView(this).apply {
            text = getString(R.string.pair_intro)
            textSize = 15f
            setPadding(0, pad / 2, 0, pad)
        })

        hostInput = EditText(this).apply {
            hint = getString(R.string.pair_host_hint)
            contentDescription = getString(R.string.pair_host_hint)
            textSize = 18f
            inputType = android.text.InputType.TYPE_CLASS_TEXT or
                android.text.InputType.TYPE_TEXT_VARIATION_URI
            setText(suggestedHost)
        }
        hostInput.addTextChangedListener(object : android.text.TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) = Unit
            override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) {
                // 地址变了，之前核对过的指纹属于另一台 Mac，必须重新连接并核对。
                invalidateCandidate()
            }
            override fun afterTextChanged(s: android.text.Editable?) = Unit
        })
        root.addView(hostInput)

        connect = Button(this).apply {
            text = getString(R.string.pair_connect)
            minHeight = touch
            setOnClickListener { handshake() }
        }
        scanButton = Button(this).apply {
            text = getString(R.string.pair_scan)
            minHeight = touch
            setOnClickListener { scan() }
        }
        root.addView(LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            addView(connect, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
            addView(scanButton, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        })

        root.addView(TextView(this).apply {
            text = getString(R.string.pair_fingerprint_label)
            textSize = 15f
            setPadding(0, pad, 0, 0)
        })
        fingerprintView = TextView(this).apply {
            textSize = 24f
            typeface = android.graphics.Typeface.MONOSPACE
            setPadding(0, 0, 0, pad / 2)
            text = ""
        }
        root.addView(fingerprintView)
        status = TextView(this).apply {
            textSize = 16f
            setPadding(0, 0, 0, pad)
            accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
        }
        root.addView(status)

        codeInput = EditText(this).apply {
            hint = getString(R.string.pair_code_hint)
            contentDescription = getString(R.string.pair_code_hint)
            textSize = 22f
            inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_VARIATION_PASSWORD
            filters = arrayOf(InputFilter.LengthFilter(6))
            imeOptions = EditorInfo.IME_ACTION_DONE
            isEnabled = false
            // 键盘上的完成键与下面的配对按钮做同一件事。
            setOnEditorActionListener { _, actionId, _ ->
                if (actionId == EditorInfo.IME_ACTION_DONE) {
                    pair()
                    true
                } else false
            }
        }
        root.addView(codeInput)
        // 明确的提交按钮，不依赖键盘上的完成键。
        submit = Button(this).apply {
            text = getString(R.string.pair_submit)
            isEnabled = false
            minHeight = touch
            setOnClickListener { pair() }
        }
        root.addView(submit)
        root.addView(Button(this).apply {
            text = getString(R.string.back)
            minHeight = touch
            setOnClickListener { finish() }
        })
        setContentView(ScrollView(this).apply { addView(root) })
    }

    /**
     * 作废正在核对的证书。改地址、重新扫描或再次握手都会调用：用户核对过的指纹
     * 只对当时那个地址有效，不能拿它去配对另一台 Mac。
     */
    private fun invalidateCandidate() {
        handshake++
        observed = null
        checkedHost = ""
        codeInput.text.clear()
        status.text = ""
        fingerprintView.text = ""
        codeInput.isEnabled = false
        submit.isEnabled = false
    }

    /** 输入框里的地址换成要拨号的主机名，不合法时返回空串。 */
    private fun enteredHost(): String = PinnedTls.parseHost(hostInput.text.toString())

    /** 按用户填的地址握手，取回证书供核对。此时不发送任何请求体。 */
    private fun handshake() {
        val target = enteredHost()
        if (target.isEmpty()) {
            invalidateCandidate()
            status.text = getString(R.string.pair_no_host)
            return
        }
        invalidateCandidate()
        val attempt = handshake
        status.text = getString(R.string.pair_connecting)
        io.execute {
            val result = runCatching { SecureApi.observe(target) }
            val cert = result.getOrNull()
            // 同一台 Mac 换了地址时，先用完整证书和原设备签名验证，再保存新地址。
            val previous = Prefs.deviceId(this)
            val reconnect = cert != null && target != Prefs.host(this) && previous.isNotEmpty() &&
                cert.der.contentEquals(Prefs.cert(this)) && runCatching {
                    SecureApi(target, cert.der, previous, DeviceKey::sign).authenticate()
                }.getOrDefault(false)
            ui.post {
                if (isFinishing || isDestroyed || attempt != handshake) return@post
                result.fold(
                    onSuccess = {
                        // 期间用户又改了地址：这份证书属于刚才那个地址，不再采用。
                        if (enteredHost() != target) return@post
                        if (reconnect) {
                            connected(target, previous, it.der)
                            return@post
                        }
                        observed = it
                        checkedHost = target
                        fingerprintView.text = it.fingerprint.chunked(4).joinToString(" ")
                        status.text = getString(R.string.pair_verify)
                        codeInput.isEnabled = true
                        submit.isEnabled = true
                        codeInput.requestFocus()
                    },
                    onFailure = {
                        status.text = getString(R.string.pair_connect_failed, it.message ?: "")
                    },
                )
            }
        }
    }

    /** 在局域网里找 Mac。找到后只填入地址，用户仍需连接并核对指纹。 */
    private fun scan() {
        invalidateCandidate()
        val attempt = handshake
        status.text = getString(R.string.pair_scanning)
        io.execute {
            val found = LanDiscovery.find()
            ui.post {
                if (isFinishing || isDestroyed || handshake != attempt) return@post
                if (found != null) {
                    hostInput.setText(found)
                    status.text = getString(R.string.pair_found, found)
                } else {
                    status.text = getString(R.string.pair_not_found)
                }
            }
        }
    }

    private fun pair() {
        // 配对码只发给指纹被核对的那个地址。输入框改过就必须先重新连接并核对指纹。
        val cert = observed ?: return
        val target = checkedHost
        if (target != enteredHost()) {
            status.text = getString(R.string.pair_recheck)
            return
        }
        val code = codeInput.text.toString().trim()
        if (!code.matches(Regex("[0-9]{6}"))) {
            status.text = getString(R.string.pair_code_invalid)
            return
        }
        if (!submit.isEnabled) return
        hostInput.isEnabled = false
        scanButton.isEnabled = false
        connect.isEnabled = false
        status.text = getString(R.string.pair_pairing)
        submit.isEnabled = false
        codeInput.isEnabled = false
        io.execute {
            // 配对码只在这次连接里发送，此时证书已经固定为用户核对过的那张。
            val result = runCatching { SecureApi.pair(target, cert.der, code, DeviceKey.publicKeyBase64()) }
            ui.post {
                if (isFinishing || isDestroyed) return@post
                result.fold(
                    onSuccess = { deviceId -> connected(target, deviceId, cert.der) },
                    onFailure = { error ->
                        hostInput.isEnabled = true
                        scanButton.isEnabled = true
                        connect.isEnabled = true
                        codeInput.text.clear()
                        status.text = getString(R.string.pair_failed, error.message ?: "")
                        codeInput.isEnabled = true
                        submit.isEnabled = true
                    },
                )
            }
        }
    }

    private fun connected(host: String, deviceId: String, cert: ByteArray) {
        stopService(Intent(this, PollService::class.java))
        Prefs.save(this, host, deviceId, cert)
        Net.reset()
        startActivity(Intent(this, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TASK))
        finish()
    }

    override fun onDestroy() {
        io.shutdownNow()
        super.onDestroy()
    }
}
