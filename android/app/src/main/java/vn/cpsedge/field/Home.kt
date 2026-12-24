package vn.cpsedge.field

import android.content.Context
import kotlin.math.asin
import kotlin.math.cos
import kotlin.math.max
import kotlin.math.sin
import kotlin.math.sqrt

/**
 * Home learned ON THE PHONE (D1): the coordinates of home never leave the device.
 *  1. night fixes 00:00-05:00 of the last 14 days (main source), else
 *  2. fixes within ±2 min of an "at home" self-report (before the first night).
 * Centre = median of the points, outliers > 300 m from it dropped, median again (robust to a few nights
 * elsewhere; the server pilot used DBSCAN, this is the light on-device version). r = max(50 m, p95 distance).
 */
data class HomeModel(val lat: Double, val lon: Double, val r: Double, val src: String, val n: Int) {
    fun distance(la: Double, lo: Double): Double = haversine(lat, lon, la, lo)

    /** "home", "away" or "unsure" for one fix, the same rule as GEOFENCE: d + a <= r / d - a > r. */
    fun zone(la: Double, lo: Double, acc: Double): String {
        val d = distance(la, lo)
        val a = max(acc, 5.0)
        return when {
            d + a <= r -> "home"
            d - a > r -> "away"
            else -> "unsure"
        }
    }

    companion object {
        const val MASK_BUFFER_M = 100.0     // a fix this close to the home zone is uploaded without coordinates
        const val MAX_ACC_M = 100.0         // coarser fixes (network provider) are not trusted (X10)
        private const val MIN_NIGHT = 30
        private const val MIN_LABEL = 5

        fun haversine(la1: Double, lo1: Double, la2: Double, lo2: Double): Double {
            val r = 6371000.0
            val p1 = Math.toRadians(la1); val p2 = Math.toRadians(la2)
            val dp = p2 - p1; val dl = Math.toRadians(lo2 - lo1)
            val h = sin(dp / 2) * sin(dp / 2) + cos(p1) * cos(p2) * sin(dl / 2) * sin(dl / 2)
            return 2 * r * asin(sqrt(h.coerceIn(0.0, 1.0)))
        }

        private fun median(v: List<Double>): Double {
            val s = v.sorted(); val n = s.size
            return if (n % 2 == 1) s[n / 2] else (s[n / 2 - 1] + s[n / 2]) / 2
        }

        fun fit(points: List<Pair<Double, Double>>, src: String): HomeModel? {
            if (points.isEmpty()) return null
            var cLat = median(points.map { it.first }); var cLon = median(points.map { it.second })
            val kept = points.filter { haversine(cLat, cLon, it.first, it.second) <= 300.0 }
            if (kept.size < max(5, points.size / 2)) return null
            cLat = median(kept.map { it.first }); cLon = median(kept.map { it.second })
            val d = kept.map { haversine(cLat, cLon, it.first, it.second) }.sorted()
            val p95 = d[((d.size - 1) * 0.95).toInt()]
            return HomeModel(cLat, cLon, max(50.0, p95), src, kept.size)
        }

        /** Learn from the local database; null while there is not enough evidence. */
        fun learn(ctx: Context): HomeModel? {
            val db = Db.get(ctx)
            val night = db.nightFixes(14, MAX_ACC_M)
            if (night.size >= MIN_NIGHT) fit(night, "night")?.let { return it }
            val lab = db.homeLabelledFixes(120, MAX_ACC_M)
            if (lab.size >= MIN_LABEL) return fit(lab, "labels")
            return null
        }

        fun save(ctx: Context, h: HomeModel?) {
            val p = ctx.getSharedPreferences("cpsedge_home", Context.MODE_PRIVATE).edit()
            if (h == null) p.clear() else p.putString("lat", h.lat.toString()).putString("lon", h.lon.toString())
                .putString("r", h.r.toString()).putString("src", h.src).putInt("n", h.n)
            p.apply()
        }

        fun load(ctx: Context): HomeModel? {
            val p = ctx.getSharedPreferences("cpsedge_home", Context.MODE_PRIVATE)
            val lat = p.getString("lat", null)?.toDoubleOrNull() ?: return null
            val lon = p.getString("lon", null)?.toDoubleOrNull() ?: return null
            val r = p.getString("r", null)?.toDoubleOrNull() ?: return null
            return HomeModel(lat, lon, r, p.getString("src", "") ?: "", p.getInt("n", 0))
        }

        fun refresh(ctx: Context): HomeModel? = learn(ctx).also { save(ctx, it) }
    }
}

/** Result of checking a self-report against the current fix. message == null: nothing to warn about. */
data class LabelCheck(val message: String?, val detail: String)

object LabelChecker {
    /** Compare "I am at home" / "I am not at home" with the latest fix (at most 3 min old). */
    fun check(ctx: Context, atHome: Boolean): LabelCheck {
        val home = Home.loadOrNull(ctx) ?: return LabelCheck(null, "home unknown")
        val fix = Db.get(ctx).lastFix(180) ?: return LabelCheck(null, "no recent fix")
        val (la, lo, acc) = fix
        if (acc > HomeModel.MAX_ACC_M) return LabelCheck(null, "fix too coarse")
        val d = home.distance(la, lo)
        val detail = "at_home=$atHome d=${d.toInt()}m acc=${acc.toInt()}m r=${home.r.toInt()}m src=${home.src}"
        return when {
            atHome && d - acc > home.r + HomeModel.MASK_BUFFER_M ->
                LabelCheck("GPS cho thấy bạn đang cách nhà khoảng ${d.toInt()} m. Bạn có chắc đang Ở NHÀ không?", detail)
            !atHome && d + acc <= home.r ->
                LabelCheck("GPS cho thấy bạn đang ở trong vùng nhà (cách tâm ${d.toInt()} m). Bạn có chắc đang KHÔNG ở nhà không?", detail)
            else -> LabelCheck(null, detail)
        }
    }
}

object Home {
    fun loadOrNull(ctx: Context): HomeModel? = HomeModel.load(ctx)
    fun refresh(ctx: Context): HomeModel? { Freezer.refresh(ctx); return HomeModel.load(ctx) }
}

/**
 * GEOFENCE-CP on the phone (v0.3): Mondrian conformal on the distance to home, calibrated ONLINE on the self-reports
 * the phone has so far (a minute's set only ever uses labels from before it). Scores: at home s = d, away s = -d.
 * Label window [t - 2 min, t + 10 min] (X11: a report covers the next minutes, hardly the past ones).
 */
data class CpModel(val qt: Double, val qf: Double, val nTrue: Int, val nFalse: Int) {
    companion object {
        const val EPS_TRUE = 0.01
        const val EPS_FALSE = 0.05

        fun conformalQ(scores: List<Double>, eps: Double): Double {
            val s = scores.sorted(); val n = s.size
            val k = Math.ceil((n + 1) * (1 - eps)).toInt()
            return if (n == 0 || k > n) Double.POSITIVE_INFINITY else s[k - 1]
        }

        fun learn(ctx: Context, home: HomeModel?): CpModel? {
            home ?: return null
            val pairs = Db.get(ctx).labelledFixes(120, 600, HomeModel.MAX_ACC_M)
            val dT = ArrayList<Double>(); val dF = ArrayList<Double>()
            for ((la, lo, atHome) in pairs) {
                val d = home.distance(la, lo)
                if (atHome) dT.add(d) else dF.add(-d)
            }
            return CpModel(conformalQ(dT, EPS_TRUE), conformalQ(dF, EPS_FALSE), dT.size, dF.size)
        }

        fun save(ctx: Context, m: CpModel?) {
            val p = ctx.getSharedPreferences("cpsedge_home", Context.MODE_PRIVATE).edit()
            if (m == null) p.remove("qt").remove("qf") else p.putString("qt", m.qt.toString())
                .putString("qf", m.qf.toString()).putInt("cp_nt", m.nTrue).putInt("cp_nf", m.nFalse)
            p.apply()
        }

        fun load(ctx: Context): CpModel? {
            val p = ctx.getSharedPreferences("cpsedge_home", Context.MODE_PRIVATE)
            val qt = p.getString("qt", null)?.toDoubleOrNull() ?: return null
            val qf = p.getString("qf", null)?.toDoubleOrNull() ?: return null
            return CpModel(qt, qf, p.getInt("cp_nt", 0), p.getInt("cp_nf", 0))
        }
    }
}

/** One fix turned into a frozen record: both sets and what may be uploaded (the rule of v0.3). */
data class Frozen(val setGeo: String, val setCp: String, val d: Double?, val kind: String)

object Freezer {
    @Volatile private var home: HomeModel? = null
    @Volatile private var cp: CpModel? = null
    @Volatile private var loaded = false

    /** Re-learn home and the CP quantiles from local data (called before each upload, every ~5 min). */
    fun refresh(ctx: Context) {
        val h = HomeModel.refresh(ctx)
        val c = CpModel.learn(ctx, h)
        CpModel.save(ctx, c)
        home = h; cp = c; loaded = true
    }

    fun current(ctx: Context): Pair<HomeModel?, CpModel?> {
        if (!loaded) { home = HomeModel.load(ctx); cp = CpModel.load(ctx); loaded = true }
        return Pair(home, cp)
    }

    fun freeze(ctx: Context, lat: Double, lon: Double, acc: Double?, inWork: Boolean): Frozen {
        val (h, c) = current(ctx)
        val a = acc ?: 999.0
        if (h == null) return Frozen("both", "both", null, if (inWork) "sealed" else "set")
        val d = h.distance(lat, lon)
        val coarse = a > HomeModel.MAX_ACC_M
        val geo = if (coarse) "both" else when (h.zone(lat, lon, a)) { "home" -> "true"; "away" -> "false"; else -> "both" }
        val cpSet = if (coarse || c == null) "both" else {
            val t = d <= c.qt; val f = -d <= c.qf
            if (t == f) "both" else if (t) "true" else "false"
        }
        val kind = when {
            !inWork -> "set"                                                   // outside work hours: sets only
            geo == "false" && !coarse && d - a > h.r + HomeModel.MASK_BUFFER_M -> "clear"
            else -> "sealed"
        }
        return Frozen(geo, cpSet, d, kind)
    }
}
