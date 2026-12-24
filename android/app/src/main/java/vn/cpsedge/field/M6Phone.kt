package vn.cpsedge.field

import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import android.content.Context
import android.os.Debug
import org.json.JSONObject
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.DoubleBuffer
import java.security.MessageDigest

/**
 * RQ6: M6 on the phone with ONNX Runtime Mobile (spec 08 §M18.4).
 *
 * Assets (written by `python -m cpsedge.predsvc.onnx_export`): m6/m6.onnx, m6/m6_replay.bin, m6/m6_meta.json.
 * Every GPS fix (about one per minute) runs ONE step: the next replayed ExtraSensory feature row goes through the
 * HistGradientBoosting model (ONNX) and through ACI (same algorithm as predsvc/online.py and
 * onnx_export.aci_replay), which gives the frozen set of that minute. This is the measured workload of M6 on the
 * device; field decisions still use the GPS freezing of Home.kt (phone sensor features are not computed here).
 * Parity: at the end of each pass the hash of the sets must equal meta.expected_sets_sha256, and p(true) must
 * match the expected ONNX Runtime value of the lab machine.
 */
object M6Phone {
    class Replay(val n: Int, val f: Int, val x: DoubleArray, val y: ByteArray, val t: IntArray, val pExp: FloatArray)

    class Model(val session: OrtSession, val meta: JSONObject, val replay: Replay, val calT: DoubleArray,
                val calF: DoubleArray, val loadMs: Long, val modelBytes: Int, val shaOk: Boolean)

    /** ACI state of one pass over the replay (a pass restarts from row 0 with the initial calibration). */
    class Pass(m: Model) {
        val epsT = m.meta.getJSONObject("eps").getDouble("true")
        val epsF = m.meta.getJSONObject("eps").getDouble("false")
        val gamma = m.meta.getDouble("gamma")
        var alphaT = epsT
        var alphaF = epsF
        var qT = qFromAlpha(m.calT, alphaT)
        var qF = qFromAlpha(m.calF, alphaF)
        val fbTime: LongArray
        val fbRow: IntArray
        var j = 0
        var i = 0
        val codes = CharArray(m.replay.n)
        val inferUs = IntArray(m.replay.n)
        var maxDp = 0.0

        init {
            val delay = m.meta.getLong("label_delay_s")
            val idx = (0 until m.replay.n).filter { m.replay.y[it] >= 0 }
                .sortedWith(compareBy<Int>({ m.replay.t[it] + delay }, { it }))
            fbTime = LongArray(idx.size) { m.replay.t[idx[it]] + delay }
            fbRow = IntArray(idx.size) { idx[it] }
        }
    }

    class Step(val code: Char, val totalUs: Int, val inferUs: Int, val annBytes: Int, val passDone: JSONObject?)

    @Volatile private var model: Model? = null
    @Volatile private var failed: String? = null
    private var pass: Pass? = null
    private var passNo = 0
    private val env: OrtEnvironment by lazy { OrtEnvironment.getEnvironment() }

    fun available(ctx: Context): Boolean = try {
        ctx.assets.list("m6")?.contains("m6.onnx") == true
    } catch (e: Exception) { false }

    fun qFromAlpha(sorted: DoubleArray, alpha: Double): Double {
        val n = sorted.size
        if (alpha <= 0) return Double.POSITIVE_INFINITY
        val k = Math.ceil((n + 1) * (1 - alpha)).toInt()
        if (k > n) return Double.POSITIVE_INFINITY
        if (k <= 0) return Double.NEGATIVE_INFINITY
        return sorted[k - 1]
    }

    fun setCode(p: Double, qT: Double, qF: Double): Char {
        val t = (1.0 - p) <= qT
        val f = p <= qF
        return if (t && !f) 'T' else if (f && !t) 'F' else 'B'
    }

    private fun readReplay(b: ByteArray): Replay {
        val bb = ByteBuffer.wrap(b).order(ByteOrder.LITTLE_ENDIAN)
        val magic = String(b, 0, 7, Charsets.US_ASCII)
        require(magic == "CPSM6R2") { "bad replay file (export again with the current onnx_export)" }
        bb.position(8)
        val n = bb.int
        val f = bb.int
        val x = DoubleArray(n * f); bb.asDoubleBuffer().get(x); bb.position(16 + 8 * n * f)
        val y = ByteArray(n); bb.get(y)
        val t = IntArray(n); bb.asIntBuffer().get(t); bb.position(16 + 8 * n * f + n + 4 * n)
        val p = FloatArray(n); bb.asFloatBuffer().get(p)
        return Replay(n, f, x, y, t, p)
    }

    @Synchronized
    fun load(ctx: Context): Model? {
        model?.let { return it }
        if (failed != null || !available(ctx)) return null
        return try {
            val t0 = System.nanoTime()
            val mb = ctx.assets.open("m6/m6.onnx").use { it.readBytes() }
            val meta = JSONObject(ctx.assets.open("m6/m6_meta.json").use { it.readBytes() }.toString(Charsets.UTF_8))
            val rp = readReplay(ctx.assets.open("m6/m6_replay.bin").use { it.readBytes() })
            val opts = OrtSession.SessionOptions().apply { setIntraOpNumThreads(1) }
            val s = env.createSession(mb, opts)
            val cal = meta.getJSONObject("cal_scores")
            val ct = cal.getJSONArray("true").let { a -> DoubleArray(a.length()) { a.getDouble(it) } }
            val cf = cal.getJSONArray("false").let { a -> DoubleArray(a.length()) { a.getDouble(it) } }
            val sha = MessageDigest.getInstance("SHA-256").digest(mb).joinToString("") { "%02x".format(it) }
            val m = Model(s, meta, rp, ct, cf, (System.nanoTime() - t0) / 1_000_000, mb.size,
                sha == meta.getString("model_sha256"))
            require(rp.f == meta.getInt("n_features") && rp.n == meta.getInt("n_rows")) { "assets do not match" }
            model = m
            Db.get(ctx).addEvent(System.currentTimeMillis() / 1000, "m6_load", JSONObject().apply {
                put("ms", m.loadMs); put("model_bytes", m.modelBytes); put("rows", rp.n); put("features", rp.f)
                put("model_sha_ok", m.shaOk); put("owner", meta.optString("owner")); put("ort", "onnxruntime-android")
                put("pss_kb", Debug.getPss())
            }.toString())
            m
        } catch (e: Throwable) {
            failed = "${e.javaClass.simpleName}: ${e.message}"
            Db.get(ctx).addEvent(System.currentTimeMillis() / 1000, "m6_error", failed ?: "")
            null
        }
    }

    /** p(true) of one replay row through ONNX Runtime; returns (p, microseconds of session.run). */
    private fun infer(m: Model, row: Int, buf: DoubleArray): Pair<Double, Int> {
        System.arraycopy(m.replay.x, row * m.replay.f, buf, 0, m.replay.f)
        val t0 = System.nanoTime()
        var p = Double.NaN
        OnnxTensor.createTensor(env, DoubleBuffer.wrap(buf, 0, m.replay.f), longArrayOf(1, m.replay.f.toLong())).use { tensor ->
            m.session.run(mapOf(m.meta.optString("input_name", "input") to tensor)).use { res ->
                val v = res.get("probabilities").get().value          // float [1][2]: class 0 = False, 1 = True
                if (v is Array<*> && v.isNotEmpty() && v[0] is FloatArray) {
                    p = (v[0] as FloatArray)[m.meta.getInt("true_index")].toDouble()
                }
            }
        }
        return Pair(p, ((System.nanoTime() - t0) / 1000).toInt())
    }

    /** Advance a pass by one row: feedback of rows whose label delay has passed, then the set of this row. */
    private fun advance(m: Model, ps: Pass, buf: DoubleArray): Pair<Char, Int> {
        val i = ps.i
        val ti = m.replay.t[i].toLong()
        while (ps.j < ps.fbTime.size && ps.fbTime[ps.j] <= ti) {
            val r = ps.fbRow[ps.j]
            val isTrue = m.replay.y[r].toInt() == 1
            val covered = ps.codes[r] == 'B' || ps.codes[r] == (if (isTrue) 'T' else 'F')
            if (isTrue) {
                ps.alphaT += ps.gamma * (ps.epsT - if (covered) 0.0 else 1.0); ps.qT = qFromAlpha(m.calT, ps.alphaT)
            } else {
                ps.alphaF += ps.gamma * (ps.epsF - if (covered) 0.0 else 1.0); ps.qF = qFromAlpha(m.calF, ps.alphaF)
            }
            ps.j++
        }
        val (p, us) = infer(m, i, buf)
        ps.maxDp = maxOf(ps.maxDp, Math.abs(p - m.replay.pExp[i].toDouble()))
        val code = setCode(p, ps.qT, ps.qF)
        ps.codes[i] = code
        ps.inferUs[i] = us
        ps.i++
        return Pair(code, us)
    }

    private fun passReport(m: Model, ps: Pass, no: Int, kind: String): JSONObject {
        val sha = MessageDigest.getInstance("SHA-256").digest(String(ps.codes).toByteArray(Charsets.US_ASCII))
            .joinToString("") { "%02x".format(it) }
        val exp = m.meta.optString("expected_sets_first_pass", "")
        var first = -1
        var diff = 0
        for (k in ps.codes.indices) if (k < exp.length && exp[k] != ps.codes[k]) { diff++; if (first < 0) first = k }
        val us = ps.inferUs.copyOf().also { it.sort() }
        return JSONObject().apply {
            put("kind", kind); put("pass", no); put("rows", m.replay.n)
            put("sets_ok", sha == m.meta.getString("expected_sets_sha256")); put("sets_differ", diff)
            put("first_differ", first); put("max_dp", ps.maxDp); put("parity_tol", m.meta.optDouble("parity_tol", 1e-5))
            put("infer_us_median", us[us.size / 2]); put("infer_us_p95", us[(us.size * 95 / 100).coerceAtMost(us.size - 1)])
            put("infer_us_max", us.last()); put("pss_kb", Debug.getPss())
        }
    }

    private val buf1 = DoubleArray(4096)

    /** One step per GPS fix. Returns null when M6 is not installed or failed to load. */
    @Synchronized
    fun step(ctx: Context, device: String, tSec: Long): Step? {
        val m = load(ctx) ?: return null
        val t0 = System.nanoTime()
        val ps = pass ?: Pass(m).also { pass = it; passNo++ }
        val buf = if (m.replay.f <= buf1.size) buf1 else DoubleArray(m.replay.f)
        val (code, inferUs) = advance(m, ps, buf)
        // the C2 annotation of this minute, as M6 would emit it (its size is ann_bytes)
        val ann = JSONObject().apply {
            put("record_id", "$device/location/${tSec / 60 * 60}"); put("attr", m.meta.optString("attr", "atHome"))
            put("set", org.json.JSONArray(when (code) { 'T' -> listOf("true"); 'F' -> listOf("false"); else -> listOf("false", "true") }))
            put("method", "aci"); put("eps", m.meta.getJSONObject("eps"))
            put("q", JSONObject().apply { put("true", fin(ps.qT)); put("false", fin(ps.qF)) })
            put("model_version", m.meta.optString("model_version"))
        }.toString().toByteArray(Charsets.UTF_8).size
        var done: JSONObject? = null
        if (ps.i >= m.replay.n) {
            done = passReport(m, ps, passNo, "minute")
            Db.get(ctx).addEvent(System.currentTimeMillis() / 1000, "m6_pass", done.toString())
            pass = null
        }
        return Step(code, ((System.nanoTime() - t0) / 1000).toInt(), inferUs, ann, done)
    }

    private fun fin(v: Double): Any = if (v.isInfinite()) (if (v > 0) "inf" else "-inf") else v

    /** Whole replay back to back on a fresh session and pass (button "Đo M6 nhanh"); runs off the main thread. */
    fun burst(ctx: Context): JSONObject {
        val m = load(ctx) ?: return JSONObject().put("error", failed ?: "M6 assets not installed")
        val t0 = System.nanoTime()
        val opts = OrtSession.SessionOptions().apply { setIntraOpNumThreads(1) }
        val mb = ctx.assets.open("m6/m6.onnx").use { it.readBytes() }
        val fresh = env.createSession(mb, opts)
        val loadMs = (System.nanoTime() - t0) / 1_000_000
        val mm = Model(fresh, m.meta, m.replay, m.calT, m.calF, loadMs, m.modelBytes, m.shaOk)
        val ps = Pass(mm)
        val buf = DoubleArray(m.replay.f)
        var peak = Debug.getPss()
        val w0 = System.nanoTime()
        while (ps.i < m.replay.n) {
            advance(mm, ps, buf)
            if (ps.i % 500 == 0) peak = maxOf(peak, Debug.getPss())
        }
        val wallMs = (System.nanoTime() - w0) / 1e6
        fresh.close()
        val rep = passReport(mm, ps, 0, "burst").apply {
            put("session_load_ms", loadMs); put("wall_ms", wallMs); put("ms_per_row_mean", wallMs / m.replay.n)
            put("peak_pss_kb", maxOf(peak, Debug.getPss()))
        }
        Db.get(ctx).addEvent(System.currentTimeMillis() / 1000, "m6_burst", rep.toString())
        return rep
    }

    fun status(): String {
        failed?.let { return "M6: LỖI $it" }
        val m = model ?: return "M6: chưa nạp"
        val ps = pass
        return "M6 (ONNX, owner ${m.meta.optString("owner")}): vòng $passNo, dòng ${ps?.i ?: 0}/${m.replay.n}" +
            (if (!m.shaOk) " · SAI sha model" else "")
    }
}
