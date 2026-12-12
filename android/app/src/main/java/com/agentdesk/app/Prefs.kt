package com.agentdesk.app

import android.content.Context

object Prefs {
    private const val NAME = "agentdesk"
    fun server(ctx: Context): String =
        ctx.getSharedPreferences(NAME, Context.MODE_PRIVATE).getString("server", "") ?: ""
    fun token(ctx: Context): String =
        ctx.getSharedPreferences(NAME, Context.MODE_PRIVATE).getString("token", "") ?: ""
    fun save(ctx: Context, server: String, token: String) {
        ctx.getSharedPreferences(NAME, Context.MODE_PRIVATE).edit()
            .putString("server", server).putString("token", token).apply()
    }
    fun clear(ctx: Context) {
        ctx.getSharedPreferences(NAME, Context.MODE_PRIVATE).edit().clear().apply()
    }
}
