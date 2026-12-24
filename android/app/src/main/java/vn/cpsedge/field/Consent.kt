package vn.cpsedge.field

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * Requests to open sealed minutes. The server cannot read them; it can only ask. The owner sees who asks, why and
 * for which minutes, and decides in the app. If the owner agrees, the phone sends the keys of exactly those minutes
 * (never the day key or the master key) at the next upload.
 */
data class OpenRequest(val id: Long, val from: Long, val to: Long, val reason: String, val requester: String) {
    fun span(): String {
        val d = SimpleDateFormat("dd/MM HH:mm", Locale.US); val h = SimpleDateFormat("HH:mm", Locale.US)
        return d.format(Date(from * 1000)) + "–" + h.format(Date(to * 1000))
    }
    fun minutes(): Int = (to / 60 - from / 60 + 1).toInt()
}

object Consent {
    private const val CHANNEL = "cpsedge_consent"
    private const val MAX_MIN = 1440

    private fun p(ctx: Context) = ctx.getSharedPreferences("cpsedge_consent", Context.MODE_PRIVATE)

    fun pending(ctx: Context): List<OpenRequest> {
        val a = JSONArray(p(ctx).getString("pending", "[]"))
        return (0 until a.length()).map { a.getJSONObject(it) }.map {
            OpenRequest(it.getLong("id"), it.getLong("from"), it.getLong("to"), it.optString("reason"),
                it.optString("requester"))
        }
    }

    /** Server answer of an upload: the requests still waiting for this phone. New ones raise a notification. */
    fun fromServer(ctx: Context, reqs: JSONArray?) {
        reqs ?: return
        val decided = p(ctx).getStringSet("decided", emptySet()) ?: emptySet()
        val keep = JSONArray()
        for (i in 0 until reqs.length()) {
            val r = reqs.getJSONObject(i)
            if (r.getLong("id").toString() !in decided) keep.put(r)
        }
        val before = pending(ctx).map { it.id }.toSet()
        p(ctx).edit().putString("pending", keep.toString()).apply()
        val now = pending(ctx).map { it.id }.toSet()
        val nm = ctx.getSystemService(NotificationManager::class.java)
        (before - now).forEach { nm.cancel(NOTIF_BASE + (it % 1000).toInt()) }   // decided or withdrawn elsewhere
        pending(ctx).filter { it.id !in before }.forEach { notifyNew(ctx, it) }
    }

    fun approve(ctx: Context, id: Long) {
        val r = pending(ctx).firstOrNull { it.id == id } ?: return
        val prefs = Prefs(ctx)
        val master = Crypto.master(ctx)
        val keys = JSONArray()
        val m0 = r.from / 60
        val m1 = minOf(r.to / 60, m0 + MAX_MIN - 1)
        for (m in m0..m1) keys.put(JSONObject().put("t", m).put("k", Crypto.hex(Crypto.minuteKey(master, prefs.deviceId, m))))
        queue(ctx, "disclose", JSONObject().put("id", id).put("keys", keys))
        done(ctx, id, "consent_approved", "id=$id minutes=${m1 - m0 + 1}")
    }

    fun deny(ctx: Context, id: Long) {
        ctx.getSystemService(NotificationManager::class.java).cancel(NOTIF_BASE + (id % 1000).toInt())
        if (pending(ctx).none { it.id == id }) return
        queue(ctx, "deny", JSONObject().put("id", id))
        done(ctx, id, "consent_denied", "id=$id")
    }

    private fun queue(ctx: Context, name: String, o: JSONObject) {
        val a = JSONArray(p(ctx).getString(name, "[]")).put(o)
        p(ctx).edit().putString(name, a.toString()).apply()
    }

    private fun done(ctx: Context, id: Long, event: String, detail: String) {
        val decided = HashSet(p(ctx).getStringSet("decided", emptySet()) ?: emptySet()).apply { add(id.toString()) }
        val rest = JSONArray()
        pending(ctx).filter { it.id != id }.forEach {
            rest.put(JSONObject().put("id", it.id).put("from", it.from).put("to", it.to).put("reason", it.reason)
                .put("requester", it.requester))
        }
        p(ctx).edit().putStringSet("decided", decided).putString("pending", rest.toString()).apply()
        Db.get(ctx).addEvent(System.currentTimeMillis() / 1000, event, detail)
        ctx.getSystemService(NotificationManager::class.java).cancel(NOTIF_BASE + (id % 1000).toInt())
    }

    /** What goes into the next upload; cleared only after the server answered 200. */
    fun outgoing(ctx: Context): Pair<JSONArray, JSONArray> {
        val dis = JSONArray(p(ctx).getString("disclose", "[]"))
        val den = JSONArray(); val d = JSONArray(p(ctx).getString("deny", "[]"))
        for (i in 0 until d.length()) den.put(d.getJSONObject(i).getLong("id"))
        return Pair(dis, den)
    }

    fun sent(ctx: Context) { p(ctx).edit().putString("disclose", "[]").putString("deny", "[]").apply() }

    private const val NOTIF_BASE = 5000

    private fun notifyNew(ctx: Context, r: OpenRequest) {
        val nm = ctx.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CHANNEL, "Yêu cầu mở dữ liệu", NotificationManager.IMPORTANCE_HIGH))
        val open = PendingIntent.getActivity(ctx, 20, Intent(ctx, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val deny = PendingIntent.getService(ctx, 21 + (r.id % 1000).toInt(),
            Intent(ctx, LocationService::class.java).setAction(LocationService.ACTION_CONSENT_DENY)
                .putExtra(LocationService.EXTRA_REQ, r.id),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val text = "${r.requester} xin mở vị trí ${r.span()} (${r.minutes()} phút). Lý do: ${r.reason}. " +
            "Chỉ các phút trong giờ làm mà có thể đang ở nhà được mở. Mở ứng dụng để đồng ý hoặc từ chối."
        val n = Notification.Builder(ctx, CHANNEL)
            .setSmallIcon(android.R.drawable.ic_dialog_info)
            .setContentTitle("Yêu cầu mở dữ liệu vị trí")
            .setContentText(text)
            .setStyle(Notification.BigTextStyle().bigText(text))
            .setContentIntent(open)
            .setAutoCancel(true)
            .addAction(Notification.Action.Builder(null, "Từ chối", deny).build())
            .build()
        nm.notify(NOTIF_BASE + (r.id % 1000).toInt(), n)
    }
}
