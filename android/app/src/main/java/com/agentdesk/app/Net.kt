package com.agentdesk.app

import android.content.Context

/** 前台看板、后台通知、语音识别与回复共用同一份设备会话。 */
object Net {
    private var current: SecureApi? = null

    @Synchronized
    fun client(ctx: Context): SecureApi? {
        current?.let { return it }
        if (!Prefs.paired(ctx)) return null
        return SecureApi(Prefs.host(ctx), requireNotNull(Prefs.cert(ctx)), Prefs.deviceId(ctx), DeviceKey::sign)
            .also { current = it }
    }

    @Synchronized
    fun reset() {
        current = null
    }
}
