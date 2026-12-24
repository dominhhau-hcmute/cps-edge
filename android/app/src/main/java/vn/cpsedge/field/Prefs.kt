package vn.cpsedge.field

import android.content.Context
import java.util.UUID

/** Settings typed by the student; the device id is random and stays the same until the app is uninstalled. */
class Prefs(ctx: Context) {
    private val p = ctx.getSharedPreferences("cpsedge", Context.MODE_PRIVATE)

    val deviceId: String
        get() = p.getString("device_id", null) ?: UUID.randomUUID().toString().also {
            p.edit().putString("device_id", it).apply()
        }
    var name: String
        get() = p.getString("name", "") ?: ""
        set(v) = p.edit().putString("name", v.trim()).apply()
    var serverUrl: String
        get() = p.getString("server", "") ?: ""
        set(v) = p.edit().putString("server", v.trim().trimEnd('/')).apply()
    var token: String
        get() = p.getString("token", "") ?: ""
        set(v) = p.edit().putString("token", v.trim()).apply()
    var workStart: String
        get() = p.getString("work_start", "08:00") ?: "08:00"
        set(v) = p.edit().putString("work_start", v.trim()).apply()
    var workEnd: String
        get() = p.getString("work_end", "17:00") ?: "17:00"
        set(v) = p.edit().putString("work_end", v.trim()).apply()
    var saturday: Boolean
        get() = p.getBoolean("saturday", false)
        set(v) = p.edit().putBoolean("saturday", v).apply()
    var sunday: Boolean
        get() = p.getBoolean("sunday", false)
        set(v) = p.edit().putBoolean("sunday", v).apply()
    var running: Boolean
        get() = p.getBoolean("running", false)
        set(v) = p.edit().putBoolean("running", v).apply()
    var lastUpload: String
        get() = p.getString("last_upload", "chưa gửi") ?: "chưa gửi"
        set(v) = p.edit().putString("last_upload", v).apply()

    /** The last self-report (v0.4.1): the screen can undo it for UNDO_SEC seconds. 0 = none. */
    var lastLabelT: Long
        get() = p.getLong("last_label_t", 0L)
        set(v) = p.edit().putLong("last_label_t", v).apply()
    var lastLabelHome: Boolean
        get() = p.getBoolean("last_label_home", false)
        set(v) = p.edit().putBoolean("last_label_home", v).apply()

    /** v0.4.3: the participant's own opt-in to send off-hours atHome sets and self-reports for the evaluation. */
    var researchOffHours: Boolean
        get() = p.getBoolean("research_offhours", false)
        set(v) = p.edit().putBoolean("research_offhours", v).apply()
    fun schedule() = Schedule.parse(workStart, workEnd, saturday, sunday)
}
