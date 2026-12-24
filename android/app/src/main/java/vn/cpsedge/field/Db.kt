package vn.cpsedge.field

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper

/** Local queue: every fix, label and event is kept until the server has acknowledged it. */
class Db private constructor(ctx: Context) : SQLiteOpenHelper(ctx, "field.db", null, 3) {
    companion object {
        @Volatile private var inst: Db? = null
        /** One helper per process: the service, the uploader and the screen share it (no "database is locked"). */
        fun get(ctx: Context): Db = inst ?: synchronized(this) {
            inst ?: Db(ctx.applicationContext).also { inst = it }
        }
    }

    override fun onCreate(db: SQLiteDatabase) {
        // lat/lon stay on the phone (home learning, CP calibration); what is uploaded is decided per fix (kind)
        db.execSQL("CREATE TABLE points (t INTEGER PRIMARY KEY, lat REAL, lon REAL, acc REAL, provider TEXT, " +
            "battery INTEGER, charging INTEGER, in_work INTEGER, sent INTEGER DEFAULT 0, kind TEXT, set_geo TEXT, " +
            "set_cp TEXT, d_home REAL, home_src TEXT, cp_qt REAL, cp_qf REAL, iv TEXT, ct TEXT, commit_h TEXT)")
        db.execSQL("CREATE TABLE labels (t INTEGER PRIMARY KEY, at_home INTEGER, sent INTEGER DEFAULT 0)")
        db.execSQL("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, t INTEGER, kind TEXT, detail TEXT, " +
            "sent INTEGER DEFAULT 0)")
        createPerf(db)
    }

    /** RQ6 (v0.4): cost of every fix on the phone, one row per stored fix. No coordinates. */
    private fun createPerf(db: SQLiteDatabase) {
        db.execSQL("CREATE TABLE IF NOT EXISTS perf (t INTEGER PRIMARY KEY, kind TEXT, freeze_us INTEGER, " +
            "seal_us INTEGER, m6_us INTEGER, m6_infer_us INTEGER, m6_set TEXT, ann_bytes INTEGER, java_kb INTEGER, " +
            "native_kb INTEGER, pss_kb INTEGER, battery INTEGER, charging INTEGER, sent INTEGER DEFAULT 0)")
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) {
        if (oldVersion >= 2) {          // v0.3 -> v0.4: keep the queue (points, labels, events), add perf
            createPerf(db)
            return
        }
        // v0.2 -> v0.3: the study restarts with a fresh install; anything left over is dropped
        for (t in listOf("points", "labels", "events", "perf")) db.execSQL("DROP TABLE IF EXISTS $t")
        onCreate(db)
    }

    private var lastPssMs = 0L

    /** Store one fix with its frozen record (sets and, in work hours when possibly at home, the sealed fix).
     *  v0.4 (RQ6): times the freezing, the sealing and one M6 step (ONNX + ACI) and stores them in `perf`. */
    fun addPoint(ctx: Context, t: Long, lat: Double, lon: Double, acc: Float?, provider: String?, battery: Int?,
                 charging: Boolean?, inWork: Boolean, device: String) {
        val accD = acc?.toDouble()
        val t0 = System.nanoTime()
        val fz = Freezer.freeze(ctx, lat, lon, accD, inWork)
        val freezeUs = ((System.nanoTime() - t0) / 1000).toInt()
        val (home, cp) = Freezer.current(ctx)
        var sealUs: Int? = null
        val v = ContentValues().apply {
            put("t", t); put("lat", lat); put("lon", lon); put("acc", acc); put("provider", provider)
            put("battery", battery); put("charging", charging?.let { if (it) 1 else 0 }); put("in_work", if (inWork) 1 else 0)
            put("kind", fz.kind); put("set_geo", fz.setGeo); put("set_cp", fz.setCp); put("d_home", fz.d)
            put("home_src", home?.src ?: "none")
            if (cp != null && !cp.qt.isInfinite()) put("cp_qt", cp.qt)
            if (cp != null && !cp.qf.isInfinite()) put("cp_qf", cp.qf)
            if (fz.kind == "sealed") {
                val t1 = System.nanoTime()
                val s = Crypto.seal(Crypto.master(ctx), device, t / 60, lat, lon, accD, fz.d, fz.setGeo, fz.setCp,
                    provider ?: "")
                sealUs = ((System.nanoTime() - t1) / 1000).toInt()
                put("iv", s.iv); put("ct", s.ct); put("commit_h", s.commit)
            }
        }
        val added = writableDatabase.insertWithOnConflict("points", null, v, SQLiteDatabase.CONFLICT_IGNORE) != -1L
        if (!added) return                              // duplicate fix (same second): measured once only
        val m6 = try { M6Phone.step(ctx, device, t) } catch (e: Throwable) {
            addEvent(System.currentTimeMillis() / 1000, "m6_error", "${e.javaClass.simpleName}: ${e.message}"); null
        }
        val rt = Runtime.getRuntime()
        val now = System.currentTimeMillis()
        val pss = if (now - lastPssMs >= 15 * 60_000L) { lastPssMs = now; android.os.Debug.getPss().toInt() } else null
        val pv = ContentValues().apply {
            put("t", t); put("kind", fz.kind); put("freeze_us", freezeUs); put("seal_us", sealUs)
            put("m6_us", m6?.totalUs); put("m6_infer_us", m6?.inferUs); put("m6_set", m6?.code?.toString())
            put("ann_bytes", m6?.annBytes)
            put("java_kb", ((rt.totalMemory() - rt.freeMemory()) / 1024).toInt())
            put("native_kb", (android.os.Debug.getNativeHeapAllocatedSize() / 1024).toInt())
            put("pss_kb", pss); put("battery", battery); put("charging", charging?.let { if (it) 1 else 0 })
        }
        writableDatabase.insertWithOnConflict("perf", null, pv, SQLiteDatabase.CONFLICT_IGNORE)
    }

    /** (lat, lon, at_home) of fixes within [t - before, t + after] of a self-report, accuracy <= maxAcc. */
    fun labelledFixes(beforeSec: Int, afterSec: Int, maxAcc: Double): List<Triple<Double, Double, Boolean>> {
        val out = ArrayList<Triple<Double, Double, Boolean>>()
        val seen = HashSet<Long>()
        readableDatabase.rawQuery(
            "SELECT p.t, p.lat, p.lon, p.acc, l.at_home FROM points p JOIN labels l ON p.t BETWEEN l.t - ? AND l.t + ? " +
                "ORDER BY p.t, ABS(p.t - l.t)", arrayOf(beforeSec.toString(), afterSec.toString())).use { c ->
            while (c.moveToNext()) {
                if (!seen.add(c.getLong(0))) continue               // a fix near two reports: the nearest one wins
                if (!c.isNull(3) && c.getDouble(3) > maxAcc) continue
                out.add(Triple(c.getDouble(1), c.getDouble(2), c.getInt(4) == 1))
            }
        }
        return out
    }

    /** Counts of the frozen records of the last 24 h by kind (for the status screen). */
    fun kinds24h(): Map<String, Int> {
        val since = System.currentTimeMillis() / 1000 - 86400
        val m = HashMap<String, Int>()
        readableDatabase.rawQuery("SELECT kind, COUNT(*) FROM points WHERE t >= ? GROUP BY kind",
            arrayOf(since.toString())).use { c -> while (c.moveToNext()) m[c.getString(0) ?: "?"] = c.getInt(1) }
        return m
    }

    fun addLabel(t: Long, atHome: Boolean) {
        val v = ContentValues().apply { put("t", t); put("at_home", if (atHome) 1 else 0) }
        writableDatabase.insertWithOnConflict("labels", null, v, SQLiteDatabase.CONFLICT_REPLACE)
    }

    fun addEvent(t: Long, kind: String, detail: String = "") {
        val v = ContentValues().apply { put("t", t); put("kind", kind); put("detail", detail) }
        writableDatabase.insert("events", null, v)
    }

    fun pending(table: String): Int =
        readableDatabase.rawQuery("SELECT COUNT(*) FROM $table WHERE sent=0", null).use { it.moveToFirst(); it.getInt(0) }

    fun total(table: String): Int =
        readableDatabase.rawQuery("SELECT COUNT(*) FROM $table", null).use { it.moveToFirst(); it.getInt(0) }

    fun lastPoint(): Pair<Long, Float?>? =
        readableDatabase.rawQuery("SELECT t, acc FROM points ORDER BY t DESC LIMIT 1", null).use {
            if (it.moveToFirst()) Pair(it.getLong(0), if (it.isNull(1)) null else it.getFloat(1)) else null
        }

    /** Night fixes (00:00-05:00 local) of the last `days` days, accuracy <= maxAcc. Stay on the phone (D1). */
    fun nightFixes(days: Int, maxAcc: Double): List<Pair<Double, Double>> {
        val since = System.currentTimeMillis() / 1000 - days * 86400L
        val cal = java.util.Calendar.getInstance()
        val out = ArrayList<Pair<Double, Double>>()
        readableDatabase.rawQuery("SELECT t, lat, lon, acc FROM points WHERE t >= ?", arrayOf(since.toString())).use { c ->
            while (c.moveToNext()) {
                if (!c.isNull(3) && c.getDouble(3) > maxAcc) continue
                cal.timeInMillis = c.getLong(0) * 1000
                if (cal.get(java.util.Calendar.HOUR_OF_DAY) < 5) out.add(Pair(c.getDouble(1), c.getDouble(2)))
            }
        }
        return out
    }

    /** Fixes within ±windowSec of an "at home" self-report (used before the first night). */
    fun homeLabelledFixes(windowSec: Int, maxAcc: Double): List<Pair<Double, Double>> {
        val out = ArrayList<Pair<Double, Double>>()
        readableDatabase.rawQuery(
            "SELECT DISTINCT p.t, p.lat, p.lon, p.acc FROM points p JOIN labels l ON l.at_home = 1 " +
                "AND p.t BETWEEN l.t - ? AND l.t + ?", arrayOf(windowSec.toString(), windowSec.toString())).use { c ->
            while (c.moveToNext()) {
                if (!c.isNull(3) && c.getDouble(3) > maxAcc) continue
                out.add(Pair(c.getDouble(1), c.getDouble(2)))
            }
        }
        return out
    }

    /** Latest fix not older than maxAgeSec: (lat, lon, acc). */
    fun lastFix(maxAgeSec: Int): Triple<Double, Double, Double>? {
        val since = System.currentTimeMillis() / 1000 - maxAgeSec
        return readableDatabase.rawQuery("SELECT lat, lon, acc FROM points WHERE t >= ? ORDER BY t DESC LIMIT 1",
            arrayOf(since.toString())).use {
            if (it.moveToFirst()) Triple(it.getDouble(0), it.getDouble(1), if (it.isNull(2)) 999.0 else it.getDouble(2)) else null
        }
    }

    /** Undo a self-report. Returns true if the server never had it (not sent yet, or off hours: sent=2, local only). */
    fun deleteLabel(t: Long): Boolean {
        val unsent = readableDatabase.rawQuery("SELECT COUNT(*) FROM labels WHERE t=? AND sent IN (0, 2)", arrayOf(t.toString()))
            .use { it.moveToFirst(); it.getInt(0) > 0 }
        writableDatabase.delete("labels", "t=?", arrayOf(t.toString()))
        return unsent
    }

    /** Drop acknowledged rows older than 14 days (home is learned from the last 14 days of fixes). */
    fun prune(nowSec: Long) {
        val cut = nowSec - 14 * 86400
        writableDatabase.delete("points", "sent=1 AND t<?", arrayOf(cut.toString()))
        writableDatabase.delete("events", "sent=1 AND t<?", arrayOf(cut.toString()))
        writableDatabase.delete("perf", "sent=1 AND t<?", arrayOf(cut.toString()))
    }
}
