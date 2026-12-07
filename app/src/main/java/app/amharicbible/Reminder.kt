package app.amharicbible

import android.app.AlarmManager
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build
import androidx.core.app.NotificationCompat
import org.json.JSONObject
import java.util.Calendar

/**
 * Daily reading reminder.
 *
 * One inexact alarm is always queued for the next HH:mm in the phone's CURRENT time zone. When it fires, the
 * receiver posts the notification and queues the next one. Boot, time-zone change and app update all re-queue
 * it (the desktop version did the same every day so a time-zone change corrected itself).
 */
object Reminder {
    private const val PREFS = "reminder"
    private const val CHANNEL = "daily_reading"
    private const val NOTIF_ID = 4101

    fun save(ctx: Context, enabled: Boolean, time: String) {
        ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putBoolean("enabled", enabled).putString("time", time).apply()
        if (enabled) schedule(ctx) else cancel(ctx)
    }

    fun isEnabled(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getBoolean("enabled", false)

    /** Re-queue the alarm from the saved preference. Cheap and idempotent. */
    fun reschedule(ctx: Context) {
        if (isEnabled(ctx)) schedule(ctx) else cancel(ctx)
    }

    private fun pending(ctx: Context): PendingIntent = PendingIntent.getBroadcast(
        ctx, 0, Intent(ctx, ReminderReceiver::class.java),
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
    )

    private fun schedule(ctx: Context) {
        val time = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString("time", "08:00") ?: "08:00"
        val (h, m) = time.split(":").let { (it.getOrNull(0)?.toIntOrNull() ?: 8) to (it.getOrNull(1)?.toIntOrNull() ?: 0) }
        val cal = Calendar.getInstance().apply {
            set(Calendar.HOUR_OF_DAY, h); set(Calendar.MINUTE, m); set(Calendar.SECOND, 0); set(Calendar.MILLISECOND, 0)
            if (timeInMillis <= System.currentTimeMillis() + 1000) add(Calendar.DAY_OF_YEAR, 1)
        }
        val am = ctx.getSystemService(Context.ALARM_SERVICE) as AlarmManager
        // Not an exact alarm (that needs a special permission): Android may deliver it a few minutes late.
        am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, cal.timeInMillis, pending(ctx))
    }

    private fun cancel(ctx: Context) {
        (ctx.getSystemService(Context.ALARM_SERVICE) as AlarmManager).cancel(pending(ctx))
    }

    /** Post a notification now. Used by the daily alarm and by the page's own `send_native_notification`. */
    fun notifyNow(ctx: Context, title: String, message: String) {
        val nm = ctx.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (Build.VERSION.SDK_INT >= 26) {
            nm.createNotificationChannel(
                NotificationChannel(CHANNEL, ctx.getString(R.string.channel_name), NotificationManager.IMPORTANCE_DEFAULT)
                    .apply { description = ctx.getString(R.string.channel_desc) },
            )
        }
        val open = PendingIntent.getActivity(
            ctx, 0, Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val n = NotificationCompat.Builder(ctx, CHANNEL)
            .setSmallIcon(R.drawable.ic_stat_book)
            .setContentTitle(title)
            .setContentText(message)
            .setStyle(NotificationCompat.BigTextStyle().bigText(message))
            .setContentIntent(open)
            .setAutoCancel(true)
            .build()
        try { nm.notify(NOTIF_ID, n) } catch (_: SecurityException) { /* notification permission denied */ }
    }

    /** Title + body for today's reminder, taken from the Python side (reading plan day or verse of the day). */
    fun todaysContent(ctx: Context): Pair<String, String> {
        return try {
            val reply = JSONObject(PyHost.call(ctx, "reminder_content", "[]"))
            val v = reply.optJSONObject("value")
            if (reply.optBoolean("ok") && v != null) v.optString("title") to v.optString("message")
            else fallback(ctx)
        } catch (_: Throwable) {
            fallback(ctx)
        }
    }

    private fun fallback(ctx: Context) = ctx.getString(R.string.channel_name) to "መጽሐፍ ቅዱስ ለማንበብ ጊዜው ነው።"
}

class ReminderReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent?) {
        val pr = goAsync()
        Thread {
            try {
                Reminder.reschedule(context)          // queue tomorrow's first, in case anything below fails
                val (title, body) = Reminder.todaysContent(context)
                Reminder.notifyNow(context, title, body)
            } finally {
                pr.finish()
            }
        }.start()
    }
}

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent?) {
        Reminder.reschedule(context)
    }
}
