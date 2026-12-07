package app.amharicbible

import android.content.Context
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File
import java.io.FileNotFoundException
import java.io.FileOutputStream
import java.util.zip.GZIPInputStream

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
            restoreDb(app, "bible.db", File(app.filesDir, "$DB_DIR/bible.db"))
            restoreDb(app, "dictionary.db", File(app.filesDir, "$DB_DIR/dictionary.db"))
            if (!Python.isStarted()) Python.start(AndroidPlatform(app))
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

    /** Rebuilds a database from assets/data/<name>.1.gz, .2.gz ... (gzip members concatenate). */
    private fun restoreDb(ctx: Context, name: String, dest: File) {
        if (dest.exists() && dest.length() > 0) return
        dest.parentFile?.mkdirs()
        val tmp = File(dest.parentFile, dest.name + ".part")
        var parts = 0
        FileOutputStream(tmp).use { out ->
            while (true) {
                val input = try { ctx.assets.open("data/$name.${parts + 1}.gz") } catch (_: FileNotFoundException) { break }
                GZIPInputStream(input.buffered(256 * 1024)).use { it.copyTo(out, 256 * 1024) }
                parts++
            }
        }
        if (parts == 0) { tmp.delete(); throw FileNotFoundException("assets/data/$name.1.gz") }
        // rename only when complete, so a killed first run can never leave a half database behind
        if (!tmp.renameTo(dest)) throw IllegalStateException("could not create ${dest.name}")
    }
}
