package vn.cpsedge.field

import java.util.Calendar

/** Simulated work hours (not the student's real job): Mon-Fri (+Sat, +Sun) between start and end, local time. */
data class Schedule(val startMin: Int, val endMin: Int, val saturday: Boolean, val sunday: Boolean = false) {
    fun inWork(tMillis: Long): Boolean {
        val c = Calendar.getInstance().apply { timeInMillis = tMillis }
        val dow = c.get(Calendar.DAY_OF_WEEK)
        val workday = dow in Calendar.MONDAY..Calendar.FRIDAY || (saturday && dow == Calendar.SATURDAY) ||
            (sunday && dow == Calendar.SUNDAY)
        val m = c.get(Calendar.HOUR_OF_DAY) * 60 + c.get(Calendar.MINUTE)
        return workday && m >= startMin && m < endMin
    }

    /** "T2-T6", "T2-T7", "T2-CN" (Sat and Sun) or "T2-T6+CN" (Sun only), then the hours; the server parses it. */
    fun label(): String {
        val days = when {
            saturday && sunday -> "T2-CN"
            saturday -> "T2-T7"
            sunday -> "T2-T6+CN"
            else -> "T2-T6"
        }
        return days + " " + fmt(startMin) + "-" + fmt(endMin)
    }

    companion object {
        fun parse(start: String, end: String, saturday: Boolean, sunday: Boolean = false): Schedule =
            Schedule(toMin(start, 8 * 60), toMin(end, 17 * 60), saturday, sunday)

        private fun toMin(s: String, dflt: Int): Int = try {
            val (h, m) = s.split(":").map { it.trim().toInt() }
            if (h in 0..24 && m in 0..59) h * 60 + m else dflt
        } catch (e: Exception) { dflt }

        private fun fmt(m: Int) = "%02d:%02d".format(m / 60, m % 60)
    }
}
