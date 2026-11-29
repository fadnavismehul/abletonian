package dev.abletonian.moveusbaudio

import android.content.Context
import android.media.MediaCodec
import android.media.MediaExtractor
import android.media.MediaFormat
import android.net.Uri
import java.nio.ByteOrder
import java.util.concurrent.locks.LockSupport
import kotlin.math.min
import kotlin.math.roundToInt

/**
 * Simple stateful linear stereo PCM resampler for converting decoded audio
 * files (e.g. 44.1 kHz MP3/WAV) to the connected USB device's sample rate
 * (e.g. 48 kHz) without heap allocations per sample.
 */
class LinearStereoResampler(
    private val inRate: Int,
    private val outRate: Int,
) {
    private var prevL: Short = 0
    private var prevR: Short = 0
    private var hasPrev = false
    private var fracPos = 0.0
    private val step = if (outRate > 0) inRate.toDouble() / outRate.toDouble() else 1.0

    fun reset() {
        prevL = 0
        prevR = 0
        hasPrev = false
        fracPos = 0.0
    }

    /**
     * Resamples `inFrames` stereo 16-bit frames into `out`, returning output frames written.
     */
    fun process(input: ShortArray, inFrames: Int, out: ShortArray): Int {
        if (inFrames <= 0) return 0
        if (inRate == outRate) {
            val count = min(inFrames, out.size / 2)
            System.arraycopy(input, 0, out, 0, count * 2)
            return count
        }

        val maxOut = out.size / 2
        var outCount = 0
        var pos = fracPos

        while (outCount < maxOut) {
            val idx = pos.toInt()
            if (idx >= inFrames) break
            val frac = (pos - idx).toFloat()

            val l0: Float
            val r0: Float
            val l1: Float
            val r1: Float
            if (idx == 0) {
                if (hasPrev) {
                    l0 = prevL.toFloat()
                    r0 = prevR.toFloat()
                } else {
                    l0 = input[0].toFloat()
                    r0 = input[1].toFloat()
                }
                l1 = input[0].toFloat()
                r1 = input[1].toFloat()
            } else {
                l0 = input[(idx - 1) * 2].toFloat()
                r0 = input[(idx - 1) * 2 + 1].toFloat()
                l1 = input[idx * 2].toFloat()
                r1 = input[idx * 2 + 1].toFloat()
            }

            out[outCount * 2] = (l0 + (l1 - l0) * frac).roundToInt().coerceIn(-32768, 32767).toShort()
            out[outCount * 2 + 1] = (r0 + (r1 - r0) * frac).roundToInt().coerceIn(-32768, 32767).toShort()
            outCount++
            pos += step
        }

        prevL = input[(inFrames - 1) * 2]
        prevR = input[(inFrames - 1) * 2 + 1]
        hasPrev = true
        fracPos = pos - inFrames
        return outCount
    }
}

/**
 * Streams decoded PCM audio from a user-selected audio file into the active
 * AudioSink, pacing cleanly to the sink's target ring fill.
 */
object AudioFileDecoder {
    private const val TIMEOUT_US = 10_000L
    private const val CHUNK_FRAMES = 256

    fun streamFile(
        context: Context,
        uri: Uri,
        targetRate: Int,
        loop: () -> Boolean,
        isRunning: () -> Boolean,
        sink: AudioSink,
        onError: (String) -> Unit,
    ) {
        val extractor = MediaExtractor()
        var codec: MediaCodec? = null
        try {
            extractor.setDataSource(context, uri, null)
            var trackIndex = -1
            var trackFormat: MediaFormat? = null
            for (i in 0 until extractor.trackCount) {
                val fmt = extractor.getTrackFormat(i)
                val mime = fmt.getString(MediaFormat.KEY_MIME) ?: continue
                if (mime.startsWith("audio/")) {
                    trackIndex = i
                    trackFormat = fmt
                    break
                }
            }
            if (trackIndex < 0 || trackFormat == null) {
                onError("Selected file has no audio track")
                return
            }
            extractor.selectTrack(trackIndex)
            val mime = trackFormat.getString(MediaFormat.KEY_MIME)!!
            var srcRate = trackFormat.getInteger(MediaFormat.KEY_SAMPLE_RATE)
            var srcChannels = trackFormat.getInteger(MediaFormat.KEY_CHANNEL_COUNT)
            AppLog.i("AudioFileDecoder: mime=$mime rate=$srcRate ch=$srcChannels -> target=$targetRate")

            codec = MediaCodec.createDecoderByType(mime).apply {
                configure(trackFormat, null, null, 0)
                start()
            }

            var resampler = LinearStereoResampler(srcRate, targetRate)
            val info = MediaCodec.BufferInfo()
            var stereoBuf = ShortArray(4096)
            var resampledBuf = ShortArray(8192)
            var sawInputEos = false

            while (isRunning()) {
                if (!sawInputEos) {
                    val inIdx = codec.dequeueInputBuffer(TIMEOUT_US)
                    if (inIdx >= 0) {
                        val inBuf = codec.getInputBuffer(inIdx)
                        val sampleSize = if (inBuf != null) extractor.readSampleData(inBuf, 0) else -1
                        if (sampleSize < 0) {
                            if (loop()) {
                                extractor.seekTo(0, MediaExtractor.SEEK_TO_CLOSEST_SYNC)
                                codec.queueInputBuffer(inIdx, 0, 0, 0, 0)
                            } else {
                                codec.queueInputBuffer(inIdx, 0, 0, 0, MediaCodec.BUFFER_FLAG_END_OF_STREAM)
                                sawInputEos = true
                            }
                        } else {
                            codec.queueInputBuffer(inIdx, 0, sampleSize, extractor.sampleTime, 0)
                            extractor.advance()
                        }
                    }
                }

                val outIdx = codec.dequeueOutputBuffer(info, TIMEOUT_US)
                if (outIdx == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                    val fmt = codec.outputFormat
                    if (fmt.containsKey(MediaFormat.KEY_SAMPLE_RATE)) {
                        srcRate = fmt.getInteger(MediaFormat.KEY_SAMPLE_RATE)
                    }
                    if (fmt.containsKey(MediaFormat.KEY_CHANNEL_COUNT)) {
                        srcChannels = fmt.getInteger(MediaFormat.KEY_CHANNEL_COUNT)
                    }
                    resampler = LinearStereoResampler(srcRate, targetRate)
                    AppLog.i("AudioFileDecoder output format: rate=$srcRate ch=$srcChannels")
                } else if (outIdx >= 0) {
                    val outBuf = codec.getOutputBuffer(outIdx)
                    if (outBuf != null && info.size > 0) {
                        outBuf.position(info.offset)
                        outBuf.limit(info.offset + info.size)
                        val shortBuf = outBuf.slice().order(ByteOrder.LITTLE_ENDIAN).asShortBuffer()
                        val totalShorts = shortBuf.remaining()
                        val inFrames = if (srcChannels > 0) totalShorts / srcChannels else 0
                        if (inFrames > 0) {
                            if (stereoBuf.size < inFrames * 2) stereoBuf = ShortArray(inFrames * 2)
                            for (f in 0 until inFrames) {
                                val l = shortBuf.get()
                                val r = if (srcChannels >= 2) shortBuf.get() else l
                                // Skip extra channels (e.g. 5.1) beyond L/R.
                                for (c in 2 until srcChannels) shortBuf.get()
                                stereoBuf[f * 2] = l
                                stereoBuf[f * 2 + 1] = r
                            }
                            val estOut = ((inFrames.toLong() * targetRate) / maxOf(1, srcRate)).toInt() + 16
                            if (resampledBuf.size < estOut * 2) resampledBuf = ShortArray(estOut * 2)
                            val outFrames = resampler.process(stereoBuf, inFrames, resampledBuf)
                            writePaced(resampledBuf, outFrames, targetRate, sink, isRunning)
                        }
                    }
                    codec.releaseOutputBuffer(outIdx, false)
                    if ((info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM) != 0) {
                        if (loop() && isRunning()) {
                            extractor.seekTo(0, MediaExtractor.SEEK_TO_CLOSEST_SYNC)
                            codec.flush()
                            resampler.reset()
                            sawInputEos = false
                        } else {
                            break
                        }
                    }
                }
            }
        } catch (e: Exception) {
            AppLog.e("AudioFileDecoder failed", e)
            onError("Could not play audio file: ${e.message ?: e.javaClass.simpleName}")
        } finally {
            try { codec?.stop() } catch (_: Exception) {}
            try { codec?.release() } catch (_: Exception) {}
            try { extractor.release() } catch (_: Exception) {}
        }
    }

    private fun writePaced(
        samples: ShortArray,
        totalFrames: Int,
        sampleRate: Int,
        sink: AudioSink,
        isRunning: () -> Boolean,
    ) {
        val chunk = ShortArray(CHUNK_FRAMES * 2)
        var offset = 0
        while (offset < totalFrames && isRunning()) {
            val batch = min(CHUNK_FRAMES, totalFrames - offset)
            val target = sink.targetFillFrames()
            val currentFill = sink.ringFillFrames()
            if (currentFill > target + CHUNK_FRAMES) {
                val waitNs = ((batch.toLong() * 1_000_000_000L) / maxOf(8000, sampleRate)) / 2
                LockSupport.parkNanos(waitNs.coerceIn(1_000_000L, 6_000_000L))
                continue
            }
            System.arraycopy(samples, offset * 2, chunk, 0, batch * 2)
            sink.writeShorts(chunk, batch)
            offset += batch
        }
    }
}
