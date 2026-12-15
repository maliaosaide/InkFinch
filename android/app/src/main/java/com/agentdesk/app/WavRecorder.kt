package com.agentdesk.app

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import java.io.ByteArrayOutputStream
import java.util.concurrent.atomic.AtomicBoolean

/** 录音过程的进展。started 在采音真正开始后才触发。 */
interface RecorderListener {
    fun onStarted(captureId: String)
    fun onComplete(captureId: String, wav: ByteArray)
    fun onError(captureId: String, message: String)
}

/**
 * 前台点麦克风后才创建。16 kHz、单声道、16 位 PCM，WAV 在内存里封装，不落盘。
 * 单段上限 60 秒，达到上限按正常完成处理。stop 与 cancel 都可从任意线程调用。
 */
class WavRecorder(
    private val captureId: String,
    private val listener: RecorderListener,
    private val isForeground: () -> Boolean = { true },
) {
    companion object {
        const val SAMPLE_RATE = 16000
        const val MAX_SECONDS = 60
        private const val MAX_BYTES = SAMPLE_RATE * 2 * MAX_SECONDS
        private const val MIN_BYTES = SAMPLE_RATE * 2 / 2   // 低于半秒视为空录音
    }

    private val cancelled = AtomicBoolean(false)
    private val stopped = AtomicBoolean(false)
    private var thread: Thread? = null

    fun start() {
        thread = Thread { record() }.also { it.start() }
    }

    /** 停止采音，把已录到的部分交给转写。 */
    fun stop() {
        stopped.set(true)
    }

    /** 丢弃本次录音，不再产生任何结果。 */
    fun cancel() {
        cancelled.set(true)
        stopped.set(true)
    }

    fun isCancelled() = cancelled.get()

    @SuppressLint("MissingPermission")   // 权限在创建之前由 MainActivity 申请
    private fun record() {
        val buffer = ByteArrayOutputStream()
        var record: AudioRecord? = null
        try {
            val minBuf = AudioRecord.getMinBufferSize(SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
            if (minBuf <= 0) throw IllegalStateException("min buffer")
            record = AudioRecord(
                MediaRecorder.AudioSource.MIC, SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT,
                maxOf(minBuf * 4, SAMPLE_RATE * 2),
            )
            if (record.state != AudioRecord.STATE_INITIALIZED) throw IllegalStateException("mic busy")
            record.startRecording()
            if (record.recordingState != AudioRecord.RECORDSTATE_RECORDING) throw IllegalStateException("not recording")
            if (cancelled.get()) return
            // 线程启动前应用已经退到后台：什么都不采，也不发任何结果。
            // 退后台时 Activity 已经取消了这次录音，这里只是兜底。
            if (!isForeground()) return
            listener.onStarted(captureId)

            val chunk = ByteArray(SAMPLE_RATE * 2 / 10)   // 100 ms
            while (!stopped.get() && buffer.size() < MAX_BYTES) {
                // 只在前台采音。不在前台时这一块都不读，已录到的部分也不转写。
                if (!isForeground()) return
                val n = record.read(chunk, 0, chunk.size)
                if (n <= 0) break
                if (cancelled.get()) return
                buffer.write(chunk, 0, minOf(n, MAX_BYTES - buffer.size()))
            }
            if (cancelled.get()) return
            if (buffer.size() < MIN_BYTES) {
                listener.onError(captureId, "没有录到声音，请再试一次")
                return
            }
            listener.onComplete(captureId, wav(buffer))
        } catch (e: Exception) {
            if (!cancelled.get()) listener.onError(captureId, "麦克风无法使用，请检查是否被其他应用占用")
        } finally {
            try {
                record?.stop()
            } catch (_: Exception) {
            }
            record?.release()
        }
    }

    /** 44 字节头的标准 PCM WAV。 */
    private fun wav(pcm: ByteArrayOutputStream): ByteArray {
        val data = pcm.toByteArray()
        val header = ByteArray(44)
        fun ascii(offset: Int, text: String) = text.toByteArray().copyInto(header, offset)
        fun int32(offset: Int, value: Int) {
            for (i in 0 until 4) header[offset + i] = (value ushr (8 * i)).toByte()
        }
        fun int16(offset: Int, value: Int) {
            header[offset] = value.toByte()
            header[offset + 1] = (value ushr 8).toByte()
        }
        ascii(0, "RIFF")
        int32(4, 36 + data.size)
        ascii(8, "WAVE")
        ascii(12, "fmt ")
        int32(16, 16)
        int16(20, 1)                 // PCM
        int16(22, 1)                 // 单声道
        int32(24, SAMPLE_RATE)
        int32(28, SAMPLE_RATE * 2)
        int16(32, 2)                 // 块对齐
        int16(34, 16)                // 位深
        ascii(36, "data")
        int32(40, data.size)
        return header + data
    }
}

