package vn.cpsedge.field

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings
import android.text.InputType
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/** One screen, built in code (no layout XML): settings, start/stop, self-labels, status. */
class MainActivity : Activity() {
    private lateinit var prefs: Prefs
    private lateinit var status: TextView
    private val ui = Handler(Looper.getMainLooper())
    private val refresh = object : Runnable {
        override fun run() { showStatus(); ui.postDelayed(this, 5000) }
    }
    private lateinit var name: EditText
    private lateinit var server: EditText
    private lateinit var token: EditText
    private lateinit var start: EditText
    private lateinit var end: EditText
    private lateinit var sat: CheckBox
    private lateinit var sun: CheckBox
    private lateinit var research: CheckBox
    private lateinit var reqBox: LinearLayout
    private var shownReqs: List<Long>? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        prefs = Prefs(this)
        val dp = resources.displayMetrics.density
        val col = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding((16 * dp).toInt(), (48 * dp).toInt(), (16 * dp).toInt(), (72 * dp).toInt())
        }
        fun caption(t: String) = TextView(this).apply { text = t; setPadding(0, (10 * dp).toInt(), 0, 0) }
        fun field(v: String, hint: String, type: Int = InputType.TYPE_CLASS_TEXT) =
            EditText(this).apply { setText(v); this.hint = hint; inputType = type; setSingleLine(true) }
        fun button(t: String, f: () -> Unit) = Button(this).apply { text = t; isAllCaps = false; setOnClickListener { f() } }

        col.addView(TextView(this).apply { text = "CPS-Edge · thu GPS thử nghiệm"; textSize = 20f })
        col.addView(caption("Mã người tham gia (do nghiên cứu viên cấp, KHÔNG ghi họ tên)"))
        name = field(prefs.name, "S01").also { col.addView(it) }
        col.addView(caption("Địa chỉ server"))
        server = field(prefs.serverUrl, "https://....trycloudflare.com", InputType.TYPE_TEXT_VARIATION_URI).also { col.addView(it) }
        col.addView(caption("Mã truy cập (token)"))
        token = field(prefs.token, "token", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD)
            .also { col.addView(it) }
        col.addView(caption("Giờ làm GIẢ LẬP (không phải giờ làm thật của bạn)"))
        val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        start = field(prefs.workStart, "08:00").also { row.addView(it, LinearLayout.LayoutParams(0, -2, 1f)) }
        end = field(prefs.workEnd, "17:00").also { row.addView(it, LinearLayout.LayoutParams(0, -2, 1f)) }
        col.addView(row)
        sat = CheckBox(this).apply { text = "Làm cả thứ Bảy"; isChecked = prefs.saturday }.also { col.addView(it) }
        sun = CheckBox(this).apply { text = "Làm cả Chủ nhật"; isChecked = prefs.sunday }.also { col.addView(it) }
        col.addView(caption("Ngoài giờ làm, mặc định app KHÔNG gửi việc bạn có ở nhà hay không. Bạn có thể tự chọn gửi " +
            "để giúp đánh giá phương pháp (không bao giờ gửi vị trí; bỏ chọn bất cứ lúc nào, áp dụng cho dữ liệu chưa gửi)."))
        research = CheckBox(this).apply {
            text = "Cho phép gửi dữ liệu ngoài giờ để phục vụ nghiên cứu (ở nhà hay không, nhãn tự báo; không có vị trí)"
            isChecked = prefs.researchOffHours
            setOnCheckedChangeListener { _, on ->
                if (on != prefs.researchOffHours) {
                    prefs.researchOffHours = on
                    Db.get(this@MainActivity).addEvent(System.currentTimeMillis() / 1000, "research_offhours", if (on) "1" else "0")
                    showStatus()
                }
            }
        }.also { col.addView(it) }

        col.addView(button("Lưu và BẮT ĐẦU thu") { save(); askPermissionsThenStart() })
        col.addView(button("Dừng thu") { LocationService.send(this, LocationService.ACTION_STOP); showStatus() })
        val lab = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        lab.addView(button("Tôi đang ở nhà") { label(true) }, LinearLayout.LayoutParams(0, -2, 1f))
        lab.addView(button("Tôi không ở nhà") { label(false) }, LinearLayout.LayoutParams(0, -2, 1f))
        col.addView(lab)
        col.addView(button("Huỷ nhãn vừa bấm (trong 10 phút)") { undoLast() })
        col.addView(button("Gửi ngay") { save(); LocationService.send(this, LocationService.ACTION_UPLOAD) })
        col.addView(button("Cho phép chạy nền (tắt tối ưu pin)") { askBatteryExemption() })
        col.addView(button("Đo M6 nhanh (ONNX, khoảng 1 phút)") { runM6Burst() })
        reqBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        col.addView(reqBox)
        status = TextView(this).apply { setPadding(0, (16 * dp).toInt(), 0, 0); setTextIsSelectable(true) }
        col.addView(status)
        setContentView(ScrollView(this).apply { addView(col) })
    }

    override fun onResume() { super.onResume(); ui.post(refresh) }
    override fun onPause() { super.onPause(); ui.removeCallbacks(refresh) }

    private fun save() {
        prefs.name = name.text.toString(); prefs.serverUrl = server.text.toString(); prefs.token = token.text.toString()
        prefs.workStart = start.text.toString(); prefs.workEnd = end.text.toString(); prefs.saturday = sat.isChecked
        prefs.sunday = sun.isChecked
    }

    private fun label(home: Boolean) {
        if (!prefs.running) { Toast.makeText(this, "Hãy bắt đầu thu trước", Toast.LENGTH_SHORT).show(); return }
        val action = if (home) LocationService.ACTION_HOME else LocationService.ACTION_AWAY
        val chk = LabelChecker.check(this, home)
        if (chk.message == null) {
            LocationService.send(this, action)
            Toast.makeText(this, if (home) "Đã ghi: ở nhà" else "Đã ghi: không ở nhà", Toast.LENGTH_SHORT).show()
            return
        }
        android.app.AlertDialog.Builder(this)
            .setTitle("Nhãn có thể sai")
            .setMessage(chk.message)
            .setPositiveButton("Vẫn ghi") { _, _ ->
                LocationService.send(this, action, checked = true)
                Toast.makeText(this, "Đã ghi theo lựa chọn của bạn", Toast.LENGTH_SHORT).show()
            }
            .setNegativeButton("Huỷ", null)
            .show()
    }

    /** v0.4.1: undo the last self-report within UNDO_SEC, with or without a warning. */
    private fun undoLast() {
        val t = prefs.lastLabelT
        val age = System.currentTimeMillis() / 1000 - t
        if (t == 0L || age > LocationService.UNDO_SEC) {
            Toast.makeText(this, "Không có nhãn nào bấm trong 10 phút qua", Toast.LENGTH_LONG).show(); return
        }
        val what = if (prefs.lastLabelHome) "\"Tôi đang ở nhà\"" else "\"Tôi không ở nhà\""
        val hhmm = SimpleDateFormat("HH:mm", Locale.US).format(Date(t * 1000))
        android.app.AlertDialog.Builder(this)
            .setTitle("Huỷ nhãn vừa bấm?")
            .setMessage("Huỷ nhãn $what lúc $hhmm (${age / 60} phút trước).")
            .setPositiveButton("Huỷ nhãn") { _, _ ->
                LocationService.undo(this, t)
                Toast.makeText(this, "Đã huỷ nhãn", Toast.LENGTH_SHORT).show()
                ui.postDelayed({ showStatus() }, 500)
            }
            .setNegativeButton("Không", null).show()
    }

    private fun askPermissionsThenStart() {
        if (prefs.serverUrl.isBlank() || prefs.token.isBlank()) {
            Toast.makeText(this, "Nhập địa chỉ server và token trước", Toast.LENGTH_LONG).show(); return
        }
        val need = mutableListOf<String>()
        if (checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) != PackageManager.PERMISSION_GRANTED) {
            need += Manifest.permission.ACCESS_FINE_LOCATION; need += Manifest.permission.ACCESS_COARSE_LOCATION
        }
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            need += Manifest.permission.POST_NOTIFICATIONS
        }
        if (need.isEmpty()) startService() else requestPermissions(need.toTypedArray(), 1)
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED) startService()
        else Toast.makeText(this, "Cần quyền vị trí CHÍNH XÁC để thu GPS", Toast.LENGTH_LONG).show()
    }

    private fun startService() {
        LocationService.send(this, LocationService.ACTION_START)
        Toast.makeText(this, "Đã bắt đầu. Có thể tắt màn hình; đừng vuốt tắt thông báo.", Toast.LENGTH_LONG).show()
        val pm = getSystemService(PowerManager::class.java)
        if (!pm.isIgnoringBatteryOptimizations(packageName)) askBatteryExemption()
        showStatus()
    }

    /** RQ6: the whole replay back to back; the result is stored as an event and shown below. */
    private fun runM6Burst() {
        if (!M6Phone.available(this)) { Toast.makeText(this, "Bản app này chưa có mô hình M6", Toast.LENGTH_LONG).show(); return }
        Toast.makeText(this, "Đang đo M6, đừng tắt màn hình…", Toast.LENGTH_SHORT).show()
        Thread {
            val r = try { M6Phone.burst(this) } catch (e: Throwable) { org.json.JSONObject().put("error", e.toString()) }
            val txt = if (r.has("error")) "lỗi: ${r.getString("error")}" else
                "${if (r.getBoolean("sets_ok")) "KHỚP" else "LỆCH ${r.getInt("sets_differ")} tập"} · " +
                "${r.getInt("rows")} dòng · trung vị ${r.getInt("infer_us_median")} µs · p95 ${r.getInt("infer_us_p95")} µs · " +
                "nạp ${r.getLong("session_load_ms")} ms · RAM đỉnh ${r.getInt("peak_pss_kb") / 1024} MB · " +
                "|Δp| max ${"%.1e".format(r.getDouble("max_dp"))}"
            getSharedPreferences("cpsedge", MODE_PRIVATE).edit().putString("m6_last", txt).apply()
            ui.post { Toast.makeText(this, "M6: $txt", Toast.LENGTH_LONG).show(); showStatus() }
        }.start()
    }

    @SuppressLint("BatteryLife")
    private fun askBatteryExemption() {
        try {
            startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName")))
        } catch (e: Exception) {
            startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
        }
    }

    /** Requests to open sealed minutes: shown with who asks, why and which minutes; the owner decides here. */
    private fun showRequests() {
        val reqs = Consent.pending(this)
        if (reqs.map { it.id } == shownReqs) return
        shownReqs = reqs.map { it.id }
        reqBox.removeAllViews()
        for (r in reqs) {
            reqBox.addView(TextView(this).apply {
                text = "YÊU CẦU MỞ DỮ LIỆU #${r.id}\n${r.requester} xin mở vị trí ${r.span()} (${r.minutes()} phút)." +
                    "\nLý do: ${r.reason}\nChỉ các phút trong giờ làm mà có thể đang ở nhà (đang được mã hoá) sẽ được mở."
                setPadding(0, 24, 0, 0)
            })
            val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
            row.addView(Button(this).apply {
                text = "Đồng ý mở"; isAllCaps = false
                setOnClickListener {
                    android.app.AlertDialog.Builder(this@MainActivity)
                        .setTitle("Mở ${r.minutes()} phút dữ liệu?")
                        .setMessage("Điện thoại sẽ gửi khoá của đúng các phút ${r.span()} cho ${r.requester}. " +
                            "Các phút khác vẫn được giữ kín. Không thể rút lại sau khi đã gửi.")
                        .setPositiveButton("Đồng ý") { _, _ ->
                            Consent.approve(this@MainActivity, r.id)
                            LocationService.send(this@MainActivity, LocationService.ACTION_UPLOAD)
                            shownReqs = null; showStatus()
                        }
                        .setNegativeButton("Chưa", null).show()
                }
            }, LinearLayout.LayoutParams(0, -2, 1f))
            row.addView(Button(this).apply {
                text = "Từ chối"; isAllCaps = false
                setOnClickListener {
                    Consent.deny(this@MainActivity, r.id)
                    LocationService.send(this@MainActivity, LocationService.ACTION_UPLOAD)
                    shownReqs = null; showStatus()
                }
            }, LinearLayout.LayoutParams(0, -2, 1f))
            reqBox.addView(row)
        }
    }

    private fun showStatus() {
        showRequests()
        val db = Db.get(this)
        val last = db.lastPoint()
        val fmt = SimpleDateFormat("dd/MM HH:mm:ss", Locale.US)
        val pm = getSystemService(PowerManager::class.java)
        val sched = prefs.schedule()
        status.text = buildString {
            appendLine("Trạng thái: " + if (prefs.running) "ĐANG THU" else "đã dừng")
            appendLine("Điểm GPS cuối: " + (last?.let { fmt.format(Date(it.first * 1000)) + "  (±${it.second?.toInt() ?: "?"} m)" } ?: "chưa có"))
            appendLine("Điểm đã thu: ${db.total("points")} · chờ gửi: ${db.pending("points")}")
            appendLine("Nhãn chờ gửi: ${db.pending("labels")}")
            val lt = prefs.lastLabelT
            if (lt > 0 && System.currentTimeMillis() / 1000 - lt <= LocationService.UNDO_SEC)
                appendLine("Nhãn vừa bấm: " + (if (prefs.lastLabelHome) "ở nhà" else "không ở nhà") +
                    " lúc " + SimpleDateFormat("HH:mm", Locale.US).format(Date(lt * 1000)) + " (còn huỷ được)")
            appendLine("Lần gửi cuối: ${prefs.lastUpload}")
            appendLine("Lịch giả lập: ${sched.label()} · bây giờ: " + if (sched.inWork(System.currentTimeMillis())) "trong giờ làm" else "ngoài giờ")
            appendLine("Tối ưu pin: " + if (pm.isIgnoringBatteryOptimizations(packageName)) "đã tắt (tốt)" else "ĐANG BẬT, hãy tắt")
            val k = db.kinds24h()
            appendLine("Bản ghi 24 giờ: ${k["clear"] ?: 0} gửi rõ (xa nhà, giờ làm) · ${k["sealed"] ?: 0} mã hoá · " +
                "${k["set"] ?: 0} chỉ gửi tập (ngoài giờ)")
            appendLine("Ký quỹ khoá (DPO + bên độc lập): " + if (Crypto.escrowConfigured(this@MainActivity)) "có" else "CHƯA cấu hình")
            val home = Home.loadOrNull(this@MainActivity)
            val fix = db.lastFix(180)
            appendLine("Vùng nhà (chỉ lưu trên máy): " + (home?.let {
                "đã học từ " + (if (it.src == "night") "điểm ban đêm" else "nhãn ở nhà") + ", r = ${it.r.toInt()} m"
            } ?: "chưa học — trong giờ làm, mọi tọa độ đều được mã hoá"))
            if (home != null && fix != null) {
                val d = home.distance(fix.first, fix.second)
                val z = when {
                    !sched.inWork(System.currentTimeMillis()) -> if (prefs.researchOffHours) "ngoài giờ: không gửi tọa độ; ĐÃ CHỌN gửi ở nhà hay không và nhãn cho nghiên cứu" else "ngoài giờ: không gửi tọa độ, không gửi ở nhà hay không, nhãn chỉ lưu trên máy"
                    fix.third > HomeModel.MAX_ACC_M -> "GPS thô (>100 m): tọa độ được mã hoá"
                    d + fix.third <= home.r -> "trong vùng nhà: tọa độ được mã hoá"
                    d - fix.third <= home.r + HomeModel.MASK_BUFFER_M -> "gần nhà (${d.toInt()} m): tọa độ được mã hoá"
                    else -> "xa nhà (${d.toInt()} m), trong giờ làm: tọa độ gửi rõ"
                }
                appendLine("Bây giờ: $z")
            }
            if (M6Phone.available(this@MainActivity)) {
                appendLine(M6Phone.status())
                appendLine("Đo M6 nhanh lần cuối: " + (getSharedPreferences("cpsedge", MODE_PRIVATE).getString("m6_last", null) ?: "chưa đo"))
            }
            append("Mã máy: ${prefs.deviceId.take(8)} · v$APP_VERSION")
        }
    }
}
