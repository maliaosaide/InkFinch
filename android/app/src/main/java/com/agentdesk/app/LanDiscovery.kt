package com.agentdesk.app

import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.SocketTimeoutException

/** 广播只用于取得候选地址，信任由配对时的证书核对建立。 */
object LanDiscovery {
    private const val QUERY = "INKFINCH?"
    private const val PORT = 9999

    /** 找到的第一台 Mac；找不到或出错时返回 null。阻塞调用，放在后台线程。 */
    fun find(): String? = try {
        DatagramSocket().use { socket ->
            socket.broadcast = true
            val query = QUERY.toByteArray()
            val buffer = ByteArray(256)
            val packet = DatagramPacket(buffer, buffer.size)
            // 广播会偶发丢包（AP 省电或过滤），多发几次再判失败。
            for (attempt in 0 until 3) {
                socket.send(DatagramPacket(query, query.size, InetAddress.getByName("255.255.255.255"), PORT))
                val deadline = System.currentTimeMillis() + 1500
                while (System.currentTimeMillis() < deadline) {
                    socket.soTimeout = (deadline - System.currentTimeMillis()).toInt().coerceAtLeast(100)
                    packet.length = buffer.size
                    try {
                        socket.receive(packet)
                    } catch (timedOut: SocketTimeoutException) {
                        break
                    }
                    val reply = String(packet.data, 0, packet.length)
                    if (reply == "INKFINCH ${PinnedTls.PORT}") return packet.address.hostAddress
                }
            }
            null
        }
    } catch (e: Exception) {
        null
    }
}
