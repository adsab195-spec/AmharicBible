package app.amharicbible

import android.content.Context
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File
import java.io.FileOutputStream

/**
 * Owns the embedded Python interpreter and the app's databases.
 *
 * The APK ships bible.db and dictionary.db as assets (about 160 MB raw). The first time the app runs they are
 * copied to private storage, where Python opens them. Imported translations, bookmarks, notes and highlights
 * live in that same copy, so they survive app updates.
 */
object PyHost {
    private const val DB_DIR = "AmharicBibleApp"

    @Volatile private var started = false
    private val lock = Any()

    /** True when the databases still have to be copied out of the APK (drives the first-run message). */
    fun needsFirstRunCopy(ctx: Context): Boolean =
        !File(ctx.filesDir, "$DB_DIR/bible.db").exists() || !File(ctx.filesDir, "$DB_DIR/dictionary.db").exists()

    /** Safe to call from any thread, any number of times. Blocks until Python and the databases are ready. */
    fun ensureReady(ctx: Context) {
        if (started) return
        synchronized(lock) {
            if (started) return
            val app = ctx.applicationContext
            if (!Python.isStarted()) Python.start(AndroidPlatform(app))
            restoreDb(app, "bible.db", File(app.filesDir, "$DB_DIR/bible.db"))
            restoreDb(app, "dictionary.db", File(app.filesDir, "$DB_DIR/dictionary.db"))
            Python.getInstance().getModule("android_entry").callAttr("start", app.filesDir.absolutePath)
            started = true
        }
    }

    /** Calls android_entry.call(method, argsJson) and returns its JSON reply ({"ok":..,"value":..}). */
    fun call(ctx: Context, method: String, argsJson: String): String {
        ensureReady(ctx)
        return Python.getInstance().getModule("android_entry")
            .callAttr("call", method, argsJson).toString()
    }

    /** Copies assets/data/<name>.xz to cache, then lets Python (lzma) unpack it into private storage. */
    private fun restoreDb(ctx: Context, name: String, dest: File) {
        if (dest.exists() && dest.length() > 0) return
        val tmp = File(ctx.cacheDir, "$name.xz")
        try {
            ctx.assets.open("data/$name.xz").use { input ->
                FileOutputStream(tmp).use { input.copyTo(it, 256 * 1024) }
            }
            Python.getInstance().getModule("android_entry").callAttr("restore_db", tmp.absolutePath, dest.absolutePath)
        } finally {
            tmp.delete()
        }
    }
}
