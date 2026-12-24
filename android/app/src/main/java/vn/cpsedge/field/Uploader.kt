package vn.cpsedge.field

import android.content.Context
import android.os.Build
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

/** Sends the pending queue in batches; rows are marked sent only after HTTP 200 (the server ignores duplicates). */
const val APP_VERSION = "0.4.3"

object Uploader {
    private const val BATCH = 2000
    private val lock = Any()

    fun uploadAll(ctx: Context): String {
        synchronized(lock) { return uploadLocked(ctx) }
    }

    @Volatile private var appCtx: Context? = null

    private fun uploadLocked(ctx: Context): String {
        appCtx = ctx.applicationContext
        val kp = ctx.getSharedPreferences("cpsedge_keys", Context.MODE_PRIVATE)
        Crypto.master(ctx)
        if (!kp.getBoolean("selftest_sent", false)) {
            Db.get(ctx).addEvent(System.currentTimeMillis() / 1000, "crypto_selftest", Crypto.selftestDetail())
            kp.edit().putBoolean("selftest_sent", true).apply()
        }
        Home.refresh(ctx)                       // re-learn home and the CP quantiles; used for the NEXT fixes only
        val prefs = Prefs(ctx)
        if (prefs.serverUrl.isBlank() || prefs.token.isBlank()) return "chưa nhập server hoặc token"
        val db = Db.get(ctx)
        var sentPts = 0
        return try {
            var more = true
            var rounds = 0
            while (more && rounds < 50) {
                val r = uploadBatch(prefs, db)
                sentPts += r
                more = r >= BATCH
                rounds++
            }
            if (!more) db.prune(System.currentTimeMillis() / 1000)
            "OK, gửi $sentPts điểm" + if (more) " (còn nữa)" else ""
        } catch (e: Exception) {
            "lỗi: ${e.javaClass.simpleName}: ${e.message}"
        }
    }

    private fun uploadBatch(prefs: Prefs, db: Db): Int {
        val ctx = appCtx ?: return 0
        val r = db.readableDatabase
        val pts = JSONArray(); val ptT = ArrayList<Long>()
        // Each fix was frozen when it arrived (Db.addPoint): its sets, its kind and, if sealed, its ciphertext.
        // Here we only copy what the kind allows: "set" (outside work hours) -> nothing about atHome: both sets are
        // sent as "both" (uninformative), no home source, no CP quantiles (v0.4.2); "clear" -> sets + coordinates;
        // "sealed" -> sets + ciphertext + commitment. The phone still computes and keeps the real sets locally.
        // v0.4.3: if the participant opted in (research mode), off-hours sets are sent as computed (no coordinates,
        // as before). The choice at upload time applies to everything not yet sent.
        val research = prefs.researchOffHours
        r.rawQuery("SELECT t, lat, lon, acc, provider, battery, charging, in_work, kind, set_geo, set_cp, home_src, " +
            "cp_qt, cp_qf, iv, ct, commit_h FROM points WHERE sent=0 ORDER BY t LIMIT $BATCH", null).use { c ->
            while (c.moveToNext()) {
                ptT.add(c.getLong(0))
                val kind = c.getString(8) ?: "set"
                val off = !research && (kind == "set" || c.getInt(7) == 0)
                pts.put(JSONObject().apply {
                    put("t", c.getLong(0)); put("kind", kind)
                    if (off) {
                        put("set_geo", "both"); put("set_cp", "both"); put("home_src", "none")
                    } else {
                        put("set_geo", c.getString(9) ?: "both"); put("set_cp", c.getString(10) ?: "both")
                        put("home_src", c.getString(11) ?: "none")
                        if (!c.isNull(12)) put("cp_qt", c.getDouble(12))
                        if (!c.isNull(13)) put("cp_qf", c.getDouble(13))
                    }
                    put("in_work", c.getInt(7))
                    if (!c.isNull(5)) put("battery", c.getInt(5))
                    if (!c.isNull(6)) put("charging", c.getInt(6))
                    when (kind) {
                        "clear" -> {
                            put("lat", c.getDouble(1)); put("lon", c.getDouble(2))
                            if (!c.isNull(3)) put("acc", c.getDouble(3))
                            put("provider", c.getString(4) ?: "")
                        }
                        "sealed" -> { put("iv", c.getString(14)); put("ct", c.getString(15)); put("commit", c.getString(16)) }
                    }
                })
            }
        }
        // v0.4.2: unless the participant opted in (v0.4.3), self-reports made outside work hours stay on the phone (sent=2: local only). They still teach the
        // home zone and the CP calibration here, but whether the owner was at home off hours never leaves the phone.
        val sched = prefs.schedule()
        fun offHours(tSec: Long) = !research && !sched.inWork(tSec * 1000)
        val labs = JSONArray(); val labT = ArrayList<Long>(); val labLocal = ArrayList<Long>()
        r.rawQuery("SELECT t, at_home FROM labels WHERE sent=0", null).use { c ->
            while (c.moveToNext()) {
                val t = c.getLong(0)
                if (offHours(t)) { labLocal.add(t); continue }
                labT.add(t)
                labs.put(JSONObject().apply { put("t", t); put("at_home", c.getInt(1) == 1) })
            }
        }
        val evs = JSONArray(); val evId = ArrayList<Long>()
        r.rawQuery("SELECT id, t, kind, detail FROM events WHERE sent=0 LIMIT 500", null).use { c ->
            while (c.moveToNext()) {
                evId.add(c.getLong(0))
                // events about an off-hours self-report (warning with distance, kept, undone) stay on the phone
                val k = c.getString(2) ?: ""
                val labelT = when (k) {
                    "label_suspect", "label_suspect_confirmed" -> c.getLong(1)
                    "label_kept", "label_undone" -> c.getString(3)?.trim()?.toLongOrNull()
                    else -> null
                }
                if (labelT != null && offHours(labelT)) continue
                evs.put(JSONObject().apply { put("t", c.getLong(1)); put("kind", c.getString(2)); put("detail", c.getString(3)) })
            }
        }
        // RQ6 (v0.4): cost rows of the fixes, no coordinates
        val perf = JSONArray(); val perfT = ArrayList<Long>()
        r.rawQuery("SELECT t, kind, freeze_us, seal_us, m6_us, m6_infer_us, m6_set, ann_bytes, java_kb, native_kb, " +
            "pss_kb, battery, charging FROM perf WHERE sent=0 ORDER BY t LIMIT $BATCH", null).use { c ->
            val names = arrayOf("t", "kind", "freeze_us", "seal_us", "m6_us", "m6_infer_us", "m6_set", "ann_bytes",
                "java_kb", "native_kb", "pss_kb", "battery", "charging")
            while (c.moveToNext()) {
                perfT.add(c.getLong(0))
                perf.put(JSONObject().apply {
                    for (k in names.indices) if (!c.isNull(k)) {
                        if (k == 1 || k == 6) put(names[k], c.getString(k)) else put(names[k], c.getLong(k))
                    }
                })
            }
        }
        val body = JSONObject().apply {
            put("device", prefs.deviceId); put("name", prefs.name); put("model", Build.MANUFACTURER + " " + Build.MODEL)
            put("sdk", Build.VERSION.SDK_INT); put("app_version", APP_VERSION)
            put("schedule", prefs.schedule().label()); put("research_offhours", research)
            put("points", pts); put("labels", labs); put("events", evs); put("perf", perf)
            val (dis, den) = Consent.outgoing(ctx)
            if (dis.length() > 0) put("disclose", dis)
            if (den.length() > 0) put("deny", den)
            val kp = ctx.getSharedPreferences("cpsedge_keys", android.content.Context.MODE_PRIVATE)
            if (!kp.getBoolean("escrow_sent", false)) Crypto.escrowPayload(ctx)?.let { put("escrow", it) }
        }.toString().toByteArray(Charsets.UTF_8)

        val conn = (URL(prefs.serverUrl + "/v1/ingest").openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"; doOutput = true; connectTimeout = 20000; readTimeout = 30000
            setRequestProperty("Content-Type", "application/json"); setRequestProperty("X-Token", prefs.token)
        }
        try {
            conn.outputStream.use { it.write(body) }
            val code = conn.responseCode
            if (code != 200) throw RuntimeException("HTTP $code")
            val answer = JSONObject(conn.inputStream.use { it.readBytes() }.toString(Charsets.UTF_8))
            Consent.sent(ctx)
            val kp = ctx.getSharedPreferences("cpsedge_keys", android.content.Context.MODE_PRIVATE)
            if (Crypto.escrowConfigured(ctx)) kp.edit().putBoolean("escrow_sent", true).apply()
            Consent.fromServer(ctx, answer.optJSONArray("requests"))
        } finally {
            conn.disconnect()
        }
        val w = db.writableDatabase
        w.beginTransaction()
        try {
            ptT.forEach { w.execSQL("UPDATE points SET sent=1 WHERE t=?", arrayOf(it)) }
            labT.forEach { w.execSQL("UPDATE labels SET sent=1 WHERE t=?", arrayOf(it)) }
            labLocal.forEach { w.execSQL("UPDATE labels SET sent=2 WHERE t=? AND sent=0", arrayOf(it)) }
            evId.forEach { w.execSQL("UPDATE events SET sent=1 WHERE id=?", arrayOf(it)) }
            perfT.forEach { w.execSQL("UPDATE perf SET sent=1 WHERE t=?", arrayOf(it)) }
            w.setTransactionSuccessful()
        } finally {
            w.endTransaction()
        }
        // RQ6: bytes on the wire for this batch (the request body); the server divides by the points
        db.addEvent(System.currentTimeMillis() / 1000, "upload_bytes",
            JSONObject().apply { put("body_bytes", body.size); put("points", ptT.size); put("perf", perfT.size)
                put("events", evs.length()); put("labels", labs.length()) }.toString())
        return ptT.size
    }
}
