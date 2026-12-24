package vn.cpsedge.field

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.location.LocationManager
import android.os.PowerManager
import android.os.BatteryManager
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.os.Looper
import com.google.android.gms.location.LocationCallback
import com.google.android.gms.location.LocationRequest
import com.google.android.gms.location.LocationResult
import com.google.android.gms.location.LocationServices
import com.google.android.gms.location.Priority
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors

/**
 * Foreground service: one GPS fix about every minute into the local queue, upload every 5 minutes.
 * The notification has two buttons so the student can label "at home" / "not at home" without opening the app.
 */
class LocationService : Service() {
    companion object {
        const val ACTION_START = "vn.cpsedge.field.START"
        const val ACTION_STOP = "vn.cpsedge.field.STOP"
        const val ACTION_HOME = "vn.cpsedge.field.HOME"
        const val ACTION_AWAY = "vn.cpsedge.field.AWAY"
        const val ACTION_UPLOAD = "vn.cpsedge.field.UPLOAD"
        const val ACTION_UNDO = "vn.cpsedge.field.UNDO_LABEL"
        const val ACTION_KEEP = "vn.cpsedge.field.KEEP_LABEL"
        const val ACTION_CONSENT_DENY = "vn.cpsedge.field.CONSENT_DENY"
        const val EXTRA_REQ = "req"
        const val EXTRA_T = "t"
        const val EXTRA_CHECKED = "checked"     // the screen already asked the user; do not warn again
        const val UNDO_SEC = 600L               // v0.4.1: a self-report can be undone from the screen for 10 minutes
        private const val WARN_ID = 43
        private const val CHANNEL = "cpsedge_field"
        private const val CHANNEL_WARN = "cpsedge_label_warn"
        private const val NOTIF_ID = 42
        private const val FIX_MS = 60_000L
        private const val UPLOAD_MS = 5 * 60_000L
        private const val WATCH_MS = 60_000L          // watchdog period
        private const val NO_FIX_MS = 5 * 60_000L     // re-request GPS after this long without a fix

        /** Undo the self-report made at time t (seconds); used by the screen button and the warning. */
        fun undo(ctx: Context, t: Long) {
            ctx.startService(Intent(ctx, LocationService::class.java).setAction(ACTION_UNDO).putExtra(EXTRA_T, t))
        }

        fun send(ctx: Context, action: String, checked: Boolean = false) {
            val i = Intent(ctx, LocationService::class.java).setAction(action).putExtra(EXTRA_CHECKED, checked)
            if (action == ACTION_START) ctx.startForegroundService(i) else ctx.startService(i)
        }
    }

    private lateinit var db: Db
    private lateinit var prefs: Prefs
    private val io = Executors.newSingleThreadExecutor()
    private var looperThread: HandlerThread? = null
    private var handler: Handler? = null
    private var started = false
    @Volatile private var lastFixMs = 0L
    private var startedMs = 0L
    private var lastKickMs = 0L
    private var wakeLock: PowerManager.WakeLock? = null
    private val request by lazy {
        LocationRequest.Builder(Priority.PRIORITY_HIGH_ACCURACY, FIX_MS)
            .setMinUpdateIntervalMillis(FIX_MS / 2)
            .setWaitForAccurateLocation(false)
            .build()
    }
    private val fused by lazy { LocationServices.getFusedLocationProviderClient(this) }

    private val callback = object : LocationCallback() {
        override fun onLocationResult(r: LocationResult) {
            val sched = prefs.schedule()
            val (bat, chg) = battery()
            if (r.locations.isNotEmpty()) lastFixMs = System.currentTimeMillis()
            for (loc in r.locations) {
                db.addPoint(this@LocationService, loc.time / 1000, loc.latitude, loc.longitude,
                    if (loc.hasAccuracy()) loc.accuracy else null, loc.provider, bat, chg, sched.inWork(loc.time),
                    prefs.deviceId)
            }
            updateNotification()
        }
    }

    /** No fix for NO_FIX_MS: log it, re-register the request and ask for one fix now (Samsung/Doze drop updates). */
    private val watchdog = object : Runnable {
        override fun run() {
            val now = System.currentTimeMillis()
            val since = now - (if (lastFixMs > 0) lastFixMs else startedMs)
            if (started && since > NO_FIX_MS && now - lastKickMs > NO_FIX_MS) {
                lastKickMs = now
                val on = locationOn()
                db.addEvent(now / 1000, if (on) "no_fix" else "location_off", "${since / 60000} min without a fix")
                if (on) kick()
                updateNotification(if (on) "Mất GPS ${since / 60000} phút, đang xin lại…" else "Vị trí đang TẮT")
            }
            handler?.postDelayed(this, WATCH_MS)
        }
    }

    private fun locationOn(): Boolean {
        val lm = getSystemService(LocationManager::class.java) ?: return true
        return if (Build.VERSION.SDK_INT >= 28) lm.isLocationEnabled
        else lm.isProviderEnabled(LocationManager.GPS_PROVIDER) || lm.isProviderEnabled(LocationManager.NETWORK_PROVIDER)
    }

    private fun kick() {
        val looper = looperThread?.looper ?: return
        try {
            fused.removeLocationUpdates(callback)
            fused.requestLocationUpdates(request, callback, looper)
            fused.getCurrentLocation(Priority.PRIORITY_HIGH_ACCURACY, null).addOnSuccessListener { loc ->
                if (loc != null) {
                    lastFixMs = System.currentTimeMillis()
                    val (bat, chg) = battery()
                    db.addPoint(this@LocationService, loc.time / 1000, loc.latitude, loc.longitude,
                        if (loc.hasAccuracy()) loc.accuracy else null, loc.provider, bat, chg,
                        prefs.schedule().inWork(loc.time), prefs.deviceId)
                    db.addEvent(System.currentTimeMillis() / 1000, "fix_recovered", "")
                }
            }
        } catch (e: SecurityException) {
            db.addEvent(System.currentTimeMillis() / 1000, "no_permission", e.message ?: "")
        }
    }

    private val uploadTick = object : Runnable {
        override fun run() {
            io.execute { prefs.lastUpload = stamp() + " " + Uploader.uploadAll(this@LocationService); updateNotification() }
            handler?.postDelayed(this, UPLOAD_MS)
        }
    }

    override fun onCreate() {
        super.onCreate()
        db = Db.get(this)
        prefs = Prefs(this)
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CHANNEL, "Thu GPS", NotificationManager.IMPORTANCE_LOW))
        nm.createNotificationChannel(NotificationChannel(CHANNEL_WARN, "Cảnh báo nhãn", NotificationManager.IMPORTANCE_HIGH))
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val now = System.currentTimeMillis()
        when (intent?.action) {
            ACTION_STOP -> {
                db.addEvent(now / 1000, "service_stop", "user")
                prefs.running = false
                io.execute { Uploader.uploadAll(this) }
                stopTracking()
                stopForeground(STOP_FOREGROUND_REMOVE)
                stopSelf()
                return START_NOT_STICKY
            }
            ACTION_HOME, ACTION_AWAY -> {
                val atHome = intent.action == ACTION_HOME
                val t = now / 1000
                if (!started) startTracking(intent.action ?: "label")
                val chk = LabelChecker.check(this, atHome)
                db.addLabel(t, atHome)
                prefs.lastLabelT = t; prefs.lastLabelHome = atHome          // v0.4.1: undoable from the screen
                if (Home.loadOrNull(this) == null || Home.loadOrNull(this)?.src == "labels") Home.refresh(this)
                when {
                    chk.message != null && intent.getBooleanExtra(EXTRA_CHECKED, false) ->
                        db.addEvent(t, "label_suspect_confirmed", chk.detail)        // user saw the warning, kept it
                    chk.message != null -> {
                        db.addEvent(t, "label_suspect", chk.detail)
                        warn(chk.message, t)
                    }
                }
                updateNotification(if (atHome) "Đã ghi: ở nhà" else "Đã ghi: không ở nhà")
                return START_STICKY
            }
            ACTION_UNDO -> {
                val t = intent.getLongExtra(EXTRA_T, 0L)
                val neverSent = db.deleteLabel(t)
                if (!neverSent) db.addEvent(now / 1000, "label_undone", t.toString())   // server deletes it too
                if (prefs.lastLabelT == t) prefs.lastLabelT = 0L
                getSystemService(NotificationManager::class.java).cancel(WARN_ID)
                if (!started) startTracking("undo")
                updateNotification("Đã huỷ nhãn")
                return START_STICKY
            }
            ACTION_KEEP -> {
                db.addEvent(now / 1000, "label_kept", intent.getLongExtra(EXTRA_T, 0L).toString())
                getSystemService(NotificationManager::class.java).cancel(WARN_ID)
                if (!started) startTracking("keep")
                return START_STICKY
            }
            ACTION_CONSENT_DENY -> {
                Consent.deny(this, intent.getLongExtra(EXTRA_REQ, -1L))
                if (!started) startTracking("consent")
                io.execute { prefs.lastUpload = stamp() + " " + Uploader.uploadAll(this); updateNotification() }
                return START_STICKY
            }
            ACTION_UPLOAD -> {
                if (!started) startTracking("upload")
                io.execute { prefs.lastUpload = stamp() + " " + Uploader.uploadAll(this); updateNotification() }
                return START_STICKY
            }
            else -> {   // START, or a restart by the system after it killed the service (intent == null)
                startTracking(if (intent == null) "restart_by_system" else "user")
                return START_STICKY
            }
        }
        @Suppress("UNREACHABLE_CODE")
        return START_STICKY
    }

    private fun startTracking(why: String) {
        val n = buildNotification("Đang thu GPS")
        try {
            if (Build.VERSION.SDK_INT >= 29) startForeground(NOTIF_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION)
            else startForeground(NOTIF_ID, n)
        } catch (e: Exception) {   // e.g. restarted in the background on Android 14 without background location
            db.addEvent(System.currentTimeMillis() / 1000, "start_failed", "$why: ${e.javaClass.simpleName}")
            prefs.running = false
            stopSelf()
            return
        }
        if (started) return
        started = true
        prefs.running = true
        db.addEvent(System.currentTimeMillis() / 1000, "service_start", why)
        val t = HandlerThread("gps").also { it.start() }
        looperThread = t
        handler = Handler(t.looper)
        startedMs = System.currentTimeMillis()
        // keep the CPU awake while tracking: on some phones Doze otherwise drops location callbacks
        wakeLock = getSystemService(PowerManager::class.java)
            ?.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "cpsedge:gps")?.also { it.acquire() }
        try {
            fused.requestLocationUpdates(request, callback, t.looper)
        } catch (e: SecurityException) {
            db.addEvent(System.currentTimeMillis() / 1000, "no_permission", e.message ?: "")
        }
        handler?.postDelayed(uploadTick, 30_000L)
        handler?.postDelayed(watchdog, WATCH_MS)
    }

    private fun stopTracking() {
        if (!started) return
        started = false
        fused.removeLocationUpdates(callback)
        handler?.removeCallbacksAndMessages(null)
        looperThread?.quitSafely()
        wakeLock?.let { if (it.isHeld) it.release() }
        wakeLock = null
    }

    override fun onTaskRemoved(rootIntent: Intent?) {
        db.addEvent(System.currentTimeMillis() / 1000, "task_removed", "app swiped away; service keeps running")
        super.onTaskRemoved(rootIntent)
    }

    override fun onDestroy() {
        if (prefs.running) db.addEvent(System.currentTimeMillis() / 1000, "service_killed", "onDestroy while running")
        stopTracking()
        io.shutdown()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun battery(): Pair<Int?, Boolean?> {
        val i = registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED)) ?: return Pair(null, null)
        val level = i.getIntExtra(BatteryManager.EXTRA_LEVEL, -1)
        val scale = i.getIntExtra(BatteryManager.EXTRA_SCALE, -1)
        val st = i.getIntExtra(BatteryManager.EXTRA_STATUS, -1)
        val pct = if (level >= 0 && scale > 0) level * 100 / scale else null
        return Pair(pct, st == BatteryManager.BATTERY_STATUS_CHARGING || st == BatteryManager.BATTERY_STATUS_FULL)
    }

    private fun pi(action: String, code: Int): PendingIntent =
        PendingIntent.getService(this, code, Intent(this, LocationService::class.java).setAction(action),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)

    private fun buildNotification(text: String): Notification {
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        return Notification.Builder(this, CHANNEL)
            .setSmallIcon(android.R.drawable.ic_menu_mylocation)
            .setContentTitle("CPS-Edge thử nghiệm")
            .setContentText(text)
            .setContentIntent(open)
            .setOngoing(true)
            .addAction(Notification.Action.Builder(null, "Tôi ở nhà", pi(ACTION_HOME, 1)).build())
            .addAction(Notification.Action.Builder(null, "Không ở nhà", pi(ACTION_AWAY, 2)).build())
            .build()
    }

    /** A separate notification: the self-report disagrees with the GPS; offer to undo it. */
    private fun warn(message: String, t: Long) {
        fun piT(action: String, code: Int): PendingIntent = PendingIntent.getService(this, code,
            Intent(this, LocationService::class.java).setAction(action).putExtra(EXTRA_T, t),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val n = Notification.Builder(this, CHANNEL_WARN)
            .setSmallIcon(android.R.drawable.stat_sys_warning)
            .setContentTitle("Nhãn có thể sai")
            .setContentText(message)
            .setStyle(Notification.BigTextStyle().bigText(message))
            .setAutoCancel(true)
            .addAction(Notification.Action.Builder(null, "Huỷ nhãn", piT(ACTION_UNDO, 10)).build())
            .addAction(Notification.Action.Builder(null, "Giữ nhãn", piT(ACTION_KEEP, 11)).build())
            .build()
        getSystemService(NotificationManager::class.java).notify(WARN_ID, n)
    }

    private fun updateNotification(extra: String? = null) {
        val last = db.lastPoint()
        val txt = extra ?: (if (last == null) "Đang chờ GPS…" else
            "GPS ${stamp(last.first * 1000)} · ±${last.second?.toInt() ?: "?"} m · chờ gửi ${db.pending("points")}")
        getSystemService(NotificationManager::class.java).notify(NOTIF_ID, buildNotification(txt))
    }

    private fun stamp(ms: Long = System.currentTimeMillis()) = SimpleDateFormat("HH:mm", Locale.US).format(Date(ms))
}
