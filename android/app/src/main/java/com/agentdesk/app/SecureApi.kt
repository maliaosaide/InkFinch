package com.agentdesk.app

import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import javax.net.ssl.HostnameVerifier
import javax.net.ssl.HttpsURLConnection
import javax.net.ssl.SSLHandshakeException
import javax.net.ssl.SSLContext
import javax.net.ssl.TrustManager
import javax.net.ssl.X509TrustManager

/** 一次 HTTP 往返。text 在 2xx 时是响应正文，其余情况是服务端给的 {detail} 中文说明。 */
data class ApiResponse(val code: Int, val text: String)

/** 服务端明确拒绝（detail 已是简短中文），或连接、证书、授权环节失败。 */
class ApiError(val code: Int, message: String) : IOException(message)

/** 握手阶段证书与固定值不一致。与网络不通区分开，提示用户重新核对指纹。 */
const val CERT_MISMATCH = -1

/**
 * 8100 入口的证书固定。只信任一张证书：配对时用户与 Mac 核对过指纹的那张叶子证书，
 * 整张 DER 逐字节比较。不经过系统或用户 CA。
 */
object PinnedTls {
    const val PORT = 8100

    fun sha256Hex(der: ByteArray) =
        MessageDigest.getInstance("SHA-256").digest(der).joinToString("") { "%02x".format(it) }

    /** 用户与 Mac 核对用的短指纹：叶子证书 DER 的 SHA-256 前 16 位。 */
    fun fingerprint(der: ByteArray) = sha256Hex(der).substring(0, 16)

    private val HOST = Regex("[A-Za-z0-9._-]+")

    fun parseHost(input: String): String = input.trim()
        .removePrefix("https://").trimEnd('/').removeSuffix(":$PORT")
        .takeIf { HOST.matches(it) }.orEmpty()

    /**
     * 打开到 https://[host]:8100[path] 的连接。[pinnedDer] 为 null 只用于配对时的握手，
     * 此时 [observed] 会收到服务器出示的叶子证书，供页面计算指纹；请求本身随后被拒绝。
     */
    fun open(
        host: String,
        path: String,
        pinnedDer: ByteArray?,
        observed: (X509Certificate) -> Unit,
    ): HttpsURLConnection {
        require(HOST.matches(host)) { "Mac 地址无效" }
        require(path.startsWith("/")) { "路径无效" }
        val trust = object : X509TrustManager {
            override fun checkClientTrusted(chain: Array<out X509Certificate>, authType: String) = Unit
            override fun checkServerTrusted(chain: Array<out X509Certificate>, authType: String) {
                val leaf = chain.firstOrNull() ?: throw CertificateException("没有证书")
                // 自定义的信任管理器不会自动核对有效期，过期证书必须在这里拒绝。
                try {
                    leaf.checkValidity()
                } catch (e: CertificateException) {
                    throw CertificateException("Mac 的证书已过期，请重新配对")
                }
                observed(leaf)
                // 只信任这张证书本身。Mac 换了网络地址后证书不变，这里仍然成立。
                if (pinnedDer == null || !pinnedDer.contentEquals(leaf.encoded)) {
                    throw CertificateException("证书与配对时不一致")
                }
            }
            override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
        }
        val context = SSLContext.getInstance("TLS")
        context.init(null, arrayOf<TrustManager>(trust), null)
        val c = URL("https://" + host + ":" + PORT + path).openConnection() as HttpsURLConnection
        c.sslSocketFactory = context.socketFactory
        // 证书的 SAN 只列出首次生成时这台 Mac 的地址，换网后可能不含当前地址。
        // 这里按实际拨号的主机核对，并再比一次对端证书，不依赖系统 CA，也不接受其它主机。
        c.hostnameVerifier = HostnameVerifier { hostname, session ->
            try {
                hostname.equals(host, ignoreCase = true) &&
                    pinnedDer != null &&
                    pinnedDer.contentEquals((session.peerCertificates.first() as X509Certificate).encoded)
            } catch (e: Exception) {
                false
            }
        }
        return c
    }
}

/** 服务端给的非 2xx 响应里的 {detail}；没有时给一句通用的中文说明。 */
fun errorDetail(code: Int, body: String?): String = try {
    JSONObject(body ?: "").optString("detail").ifBlank { null } ?: "Mac 拒绝了请求（" + code + "）"
} catch (e: Exception) {
    "Mac 拒绝了请求（" + code + "）"
}

/** 配对时从握手里取出的信息：给用户核对的短指纹，以及要固定的整张证书。 */
class ObservedCert(val fingerprint: String, val der: ByteArray)

/**
 * 配对 Mac 的 8100 入口。证书固定在配对时用户核对过的叶子证书上；授权令牌只在内存里，
 * 进程重启或过期后用 Keystore 里的设备密钥重新换取。
 *
 * 这个类的方法可以从多个线程调用。令牌的换取与刷新在内部串行，前后台不会同时
 * 用同一个挑战做两次交换。
 */
class SecureApi(
    private val host: String,
    pinnedDer: ByteArray,
    private val deviceId: String,
    private val signer: (String) -> String,
) {
    companion object {
        const val JSON = "application/json"
        const val WAV = "audio/wav"

        /** 配对前握手：取回证书供核对，不发任何请求体。 */
        fun observe(host: String): ObservedCert {
            var seen: X509Certificate? = null
            val c = PinnedTls.open(host, "/v1/healthz", null) { seen = it }
            c.connectTimeout = 8000
            c.readTimeout = 8000
            try {
                c.responseCode
            } catch (_: IOException) {
                // 首次握手只观察有效证书。没有固定值时，信任管理器会中止握手。
            } finally {
                c.disconnect()
            }
            val leaf = seen ?: throw ApiError(0, "连接失败，请检查地址和证书有效期")
            return ObservedCert(PinnedTls.fingerprint(leaf.encoded), leaf.encoded)
        }

        /** 用一次性配对码登记设备公钥，返回 Mac 分配的设备身份。 */
        fun pair(host: String, cert: ByteArray, code: String, publicKey: String): String {
            val body = JSONObject().put("code", code).put("publicKey", publicKey).toString()
            val c = PinnedTls.open(host, "/v1/pair", cert) {}
            c.requestMethod = "POST"
            c.connectTimeout = 8000
            c.readTimeout = 8000
            c.instanceFollowRedirects = false
            c.doOutput = true
            c.setFixedLengthStreamingMode(body.toByteArray().size)
            c.setRequestProperty("Content-Type", JSON)
            // 写配对码时就会握手。证书不是用户核对过的那张，这里就失败，配对码不会发出去。
            val (status, text) = try {
                c.outputStream.use { it.write(body.toByteArray()) }
                val code = c.responseCode
                code to read(c, code)
            } catch (e: SSLHandshakeException) {
                throw ApiError(CERT_MISMATCH, "Mac 的证书与核对时不一致，请重新连接并核对指纹")
            } catch (e: Exception) {
                throw ApiError(0, "连不上 Mac")
            } finally {
                c.disconnect()
            }
            if (status !in 200..299) throw ApiError(status, errorDetail(status, text))
            return JSONObject(text).getString("deviceId")
        }

        private fun read(c: HttpURLConnection, code: Int): String {
            val stream = if (code in 200..299) c.inputStream else c.errorStream
            return stream?.use { stream.readBytes().toString(Charsets.UTF_8) } ?: ""
        }
    }

    private val pinned = pinnedDer.copyOf()
    private var token: String? = null
    private val lock = Any()

    /** 用挑战签名换一个新的短期令牌。失败时保持未授权状态。 */
    fun authenticate(): Boolean = synchronized(lock) {
        val asked = send("POST", "/v1/challenge", json("deviceId" to deviceId), JSON, emptyMap(), 8000)
        if (asked.code !in 200..299) return false
        val challenge = JSONObject(asked.text).getString("challenge")
        val signature = try {
            signer(challenge)
        } catch (e: Exception) {
            return false
        }
        val answered = send(
            "POST", "/v1/auth",
            json("deviceId" to deviceId, "signature" to signature), JSON, emptyMap(),
            8000,
        )
        token = if (answered.code in 200..299) JSONObject(answered.text).getString("token") else null
        token != null
    }

    /** 带授权的 JSON 请求。401 时重新验证一次并原样重试一次。 */
    fun request(method: String, path: String, body: String? = null, readTimeoutMs: Int = 10000): String {
        val response = exchange(method, path, body?.toByteArray(), JSON, emptyMap(), readTimeoutMs, retryable = true)
        if (response.code !in 200..299) throw ApiError(response.code, errorDetail(response.code, response.text))
        return response.text
    }

    /** 上传录音。401 时不自动重发，避免同一段录音被识别两次。 */
    fun upload(wav: ByteArray, captureId: String, provider: String): String {
        val headers = mapOf("X-Capture-Id" to captureId, "X-ASR-Provider" to provider)
        val response = exchange(
            "POST", "/v1/transcriptions", wav, WAV, headers, readTimeoutMs = 120000, retryable = false,
        )
        if (response.code !in 200..299) throw ApiError(response.code, errorDetail(response.code, response.text))
        return response.text
    }

    /**
     * 读取看板快照。[after] 为空时立即返回完整快照；否则服务端在内容变化或超时后回应，
     * 没有变化返回 null（HTTP 204）。
     */
    fun board(after: String? = null): JSONObject? {
        val path = if (after == null) "/v1/board" else "/v1/board?after=" + after
        val response = exchange("GET", path, null, null, emptyMap(), readTimeoutMs = 30000, retryable = true)
        if (response.code == 204) return null
        if (response.code !in 200..299) throw ApiError(response.code, errorDetail(response.code, response.text))
        return JSONObject(response.text)
    }

    /** 一次带授权的往返。401 时重新验证一次并原样重试一次（录音除外）。 */
    private fun exchange(
        method: String,
        path: String,
        body: ByteArray?,
        contentType: String?,
        headers: Map<String, String>,
        readTimeoutMs: Int,
        retryable: Boolean,
    ): ApiResponse {
        val sentHeaders = authorized(headers)
        val first = send(method, path, body, contentType, sentHeaders, readTimeoutMs)
        if (first.code != 401) return first
        synchronized(lock) {
            // 另一个请求可能已经刷新了会话，只作废本次被拒的令牌。
            if (sentHeaders["Authorization"] == "Bearer $token") token = null
        }
        if (!retryable) return first
        return send(method, path, body, contentType, authorized(headers), readTimeoutMs)
    }

    /** 当前令牌；没有时先换取。 */
    private fun authorized(headers: Map<String, String>): Map<String, String> {
        val bearer = synchronized(lock) {
            token ?: if (authenticate()) token!! else throw ApiError(401, "设备授权已失效，请重新配对")
        }
        return headers + ("Authorization" to "Bearer " + bearer)
    }

    private fun send(
        method: String,
        path: String,
        body: ByteArray?,
        contentType: String?,
        headers: Map<String, String>,
        readTimeoutMs: Int,
    ): ApiResponse {
        val c = PinnedTls.open(host, path, pinned) {}
        c.requestMethod = method
        c.connectTimeout = 8000
        c.readTimeout = readTimeoutMs
        c.instanceFollowRedirects = false
        for ((key, value) in headers) c.setRequestProperty(key, value)
        if (body != null) {
            c.doOutput = true
            c.setFixedLengthStreamingMode(body.size)
            c.setRequestProperty("Content-Type", contentType ?: JSON)
        }
        // 写请求体时就会握手。带请求体的请求在下面这一步就失败，所以两种情况放在同一个 try 里。
        val code = try {
            if (body != null) c.outputStream.use { it.write(body) }
            c.responseCode
        } catch (e: SSLHandshakeException) {
            // 握手失败几乎都是证书变了：Mac 重装、换机，或有人在中间。
            // 这和网络不通是两回事，要引导用户重新核对指纹。
            throw ApiError(CERT_MISMATCH, "Mac 的证书与配对时不一致，请重新配对并核对指纹")
        } catch (e: Exception) {
            throw ApiError(0, "连不上 Mac")
        }
        val text = try {
            read(c, code)
        } finally {
            c.disconnect()
        }
        return ApiResponse(code, text)
    }

    private fun json(vararg fields: Pair<String, String>): ByteArray {
        val json = JSONObject()
        for ((key, value) in fields) json.put(key, value)
        return json.toString().toByteArray()
    }
}
