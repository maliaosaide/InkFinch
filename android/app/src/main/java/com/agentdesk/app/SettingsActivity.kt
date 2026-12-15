package com.agentdesk.app

import android.app.AlertDialog
import android.content.Intent
import android.os.Bundle
import android.widget.Button
import android.widget.CheckBox
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity

class SettingsActivity : AppCompatActivity() {
    private lateinit var consent: CheckBox

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (!Prefs.paired(this)) {
            finish()
            return
        }
        val pad = (16 * resources.displayMetrics.density).toInt()
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad, pad, pad)
        }
        root.addView(TextView(this).apply {
            text = getString(R.string.settings_title)
            textSize = 26f
        })

        root.addView(TextView(this).apply {
            text = getString(R.string.settings_mac, Prefs.host(this@SettingsActivity))
            textSize = 18f
            setPadding(0, pad, 0, pad / 2)
        })
        root.addView(TextView(this).apply {
            val der = requireNotNull(Prefs.cert(this@SettingsActivity))
            text = getString(R.string.pair_fingerprint_label) + "  " +
                PinnedTls.fingerprint(der).chunked(4).joinToString(" ")
            textSize = 16f
            setPadding(0, 0, 0, pad)
        })
        root.addView(Button(this).apply {
            setText(R.string.settings_change)
            setOnClickListener { startActivity(Intent(this@SettingsActivity, PairingActivity::class.java)) }
        })
        root.addView(Button(this).apply {
            setText(R.string.settings_disconnect)
            setOnClickListener { confirmRevoke() }
        })

        // ---- 语音识别
        root.addView(TextView(this).apply {
            text = getString(R.string.settings_cloud_title)
            textSize = 18f
            setPadding(0, pad, 0, pad / 2)
        })
        consent = CheckBox(this).apply {
            text = getString(R.string.settings_cloud_consent)
            textSize = 15f
            minHeight = (48 * resources.displayMetrics.density).toInt()
            setOnCheckedChangeListener { _, checked ->
                // 只有用户自己改这一项才写回。onResume 里按已保存的状态勾选时 listener 不触发。
                if (!restoring) Prefs.setCloudConsent(this@SettingsActivity, checked)
            }
        }
        root.addView(consent)
        root.addView(TextView(this).apply {
            text = getString(R.string.settings_cloud_consent_hint)
            textSize = 14f
            setPadding(0, 0, 0, pad)
        })

        root.addView(Button(this).apply {
            text = getString(R.string.back)
            setOnClickListener { finish() }
        })

        setContentView(ScrollView(this).apply { addView(root) })
    }

    /** onResume 里按已保存的状态勾选复选框时为 true，避免把这次勾选当成用户的修改。 */
    private var restoring = false

    override fun onResume() {
        super.onResume()
        restoring = true
        consent.isChecked = Prefs.cloudConsent(this)
        restoring = false
    }

    private fun confirmRevoke() {
        AlertDialog.Builder(this)
            .setMessage(R.string.settings_disconnect_prompt)
            .setPositiveButton(R.string.settings_disconnect) { _, _ -> revoke() }
            .setNegativeButton(R.string.back, null)
            .show()
    }

    /** 只解除手机这一侧的授权。Mac 上的设备记录由用户在 Mac 本机撤销。 */
    private fun revoke() {
        Prefs.clear(this)
        Net.reset()
        DeviceKey.delete()
        stopService(Intent(this, PollService::class.java))
        startActivity(Intent(this, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TASK))
        finish()
    }
}
