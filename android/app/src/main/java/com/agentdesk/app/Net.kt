package com.agentdesk.app

import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

object Net {
    fun get(url: String, timeoutMs: Int = 8000): String? = try {
        val c = URL(url).openConnection() as HttpURLConnection
        c.connectTimeout = timeoutMs
        c.readTimeout = timeoutMs
        c.requestMethod = "GET"
        if (c.responseCode == 200) c.inputStream.bufferedReader().readText() else null
    } catch (e: Exception) {
        null
    }

    fun postJson(url: String, body: String, timeoutMs: Int = 8000): String? = try {
        val c = URL(url).openConnection() as HttpURLConnection
        c.connectTimeout = timeoutMs
        c.readTimeout = timeoutMs
        c.requestMethod = "POST"
        c.doOutput = true
        c.setRequestProperty("Content-Type", "application/json")
        c.outputStream.use { it.write(body.toByteArray()) }
        if (c.responseCode == 200) c.inputStream.bufferedReader().readText() else null
    } catch (e: Exception) {
        null
    }

    fun pair(server: String, code: String): String? {
        val body = JSONObject().put("code", code).toString()
        val resp = postJson("${server.trimEnd('/')}/pair", body) ?: return null
        return try {
            val j = JSONObject(resp)
            if (j.optBoolean("ok")) j.optString("token").ifEmpty { null } else null
        } catch (e: Exception) {
            null
        }
    }
}
