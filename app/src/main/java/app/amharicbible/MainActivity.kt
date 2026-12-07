package app.amharicbible

import android.Manifest
import android.content.Context
import android.content.pm.ApplicationInfo
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.drawable.ColorDrawable
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.print.PrintAttributes
import android.print.PrintManager
import android.provider.OpenableColumns
import android.util.Base64
import android.view.Gravity
import android.view.ViewGroup
import android.webkit.JavascriptInterface
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.TextView
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.webkit.WebViewAssetLoader
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayInputStream
import java.io.File
import java.util.concurrent.Executors

/**
 * The whole app is the existing web UI (assets/web) shown in a WebView. Everything the desktop version asked
 * Python/pywebview for goes through [Bridge.call] into the embedded Python backend; the few things that need
 * Android UI (file pickers, notifications, printing) are completed here.
 */
class MainActivity : ComponentActivity() {

    private lateinit var web: WebView
    private lateinit var overlay: TextView
    private val worker = Executors.newSingleThreadExecutor()      // one request at a time: SQLite stays single-threaded
    private var pendingPick: ((Uri?) -> Unit)? = null

    private val openDoc = registerForActivityResult(ActivityResultContracts.OpenDocument()) { finishPick(it) }
    private val createJson = registerForActivityResult(ActivityResultContracts.CreateDocument("application/json")) { finishPick(it) }
    private val createPng = registerForActivityResult(ActivityResultContracts.CreateDocument("image/png")) { finishPick(it) }
    private val askNotifications = registerForActivityResult(ActivityResultContracts.RequestPermission()) { }

    private fun finishPick(uri: Uri?) {
        val cb = pendingPick
        pendingPick = null
        cb?.invoke(uri)
    }

    // ------------------------------------------------------------------ lifecycle
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val dark = getSharedPreferences("ui", MODE_PRIVATE).getString("theme", "light") == "dark"
        applyBars(dark)

        val root = FrameLayout(this)
        web = WebView(this).apply {
            layoutParams = ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
            setBackgroundColor(bgColor(dark))
            overScrollMode = WebView.OVER_SCROLL_NEVER
        }
        overlay = TextView(this).apply {
            text = getString(if (PyHost.needsFirstRunCopy(this@MainActivity)) R.string.loading_first else R.string.loading)
            gravity = Gravity.CENTER
            setPadding(48, 48, 48, 48)
            textSize = 16f
            setTextColor(if (dark) Color.parseColor("#D8D2C4") else Color.parseColor("#5A4A32"))
            setBackgroundColor(bgColor(dark))
        }
        root.addView(web)
        root.addView(overlay, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        setContentView(root)

        if (applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE != 0) WebView.setWebContentsDebuggingEnabled(true)
        configureWebView()

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                // Let the page close a panel / go back first; leave the app only when it has nothing to undo.
                web.evaluateJavascript("(window.__androidBack ? window.__androidBack() : false)") { handled ->
                    if (handled != "true") moveTaskToBack(true)
                }
            }
        })

        // Start Python and the databases off the UI thread, then load the page.
        worker.execute {
            try {
                PyHost.ensureReady(this)
                syncReminderFromBackend()
                runOnUiThread { web.loadUrl(START_URL) }
            } catch (t: Throwable) {
                runOnUiThread {
                    overlay.text = "Could not start the Bible backend:\n\n${t.javaClass.simpleName}: ${t.message}"
                    overlay.textSize = 13f
                }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        Reminder.reschedule(this)
    }

    override fun onDestroy() {
        web.removeJavascriptInterface("AndroidBridge")
        web.destroy()
        super.onDestroy()
    }

    // --------------------------------------------------------------------- WebView
    private fun configureWebView() {
        val loader = WebViewAssetLoader.Builder()
            .addPathHandler("/assets/", WebViewAssetLoader.AssetsPathHandler(this))
            .build()

        web.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true            // localStorage: remembers the theme for a flash-free start
            allowFileAccess = false
            allowContentAccess = false
            textZoom = 100                      // the app has its own font-size control
            setSupportZoom(false)
            builtInZoomControls = false
            mediaPlaybackRequiresUserGesture = true
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
        }
        web.addJavascriptInterface(Bridge(), "AndroidBridge")
        web.webViewClient = object : WebViewClient() {
            override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse? {
                loader.shouldInterceptRequest(request.url)?.let { return it }
                // Fully offline app: nothing else may be loaded.
                return WebResourceResponse("text/plain", "utf-8", 403, "Blocked", emptyMap(), ByteArrayInputStream(ByteArray(0)))
            }

            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest) = true

            override fun onPageFinished(view: WebView, url: String) {
                overlay.postDelayed({ overlay.visibility = android.view.View.GONE }, 150)
            }
        }
    }

    private fun bgColor(dark: Boolean) = if (dark) Color.parseColor("#121212") else Color.parseColor("#F4F1EA")

    private fun applyBars(dark: Boolean) {
        val c = bgColor(dark)
        window.setBackgroundDrawable(ColorDrawable(c))
        window.statusBarColor = c
        window.navigationBarColor = c
        WindowInsetsControllerCompat(window, window.decorView).apply {
            isAppearanceLightStatusBars = !dark
            isAppearanceLightNavigationBars = !dark
        }
        if (this::web.isInitialized) web.setBackgroundColor(c)
        getSharedPreferences("ui", MODE_PRIVATE).edit().putString("theme", if (dark) "dark" else "light").apply()
    }

    // ------------------------------------------------------------- bridge plumbing
    private fun respond(id: String, envelope: String) {
        runOnUiThread {
            if (isDestroyed) return@runOnUiThread
            web.evaluateJavascript("window.__bridgeResolve(${JSONObject.quote(id)},${JSONObject.quote(envelope)})", null)
        }
    }

    private fun ok(value: Any?): String = JSONObject().put("ok", true).put("value", value ?: JSONObject.NULL).toString()
    private fun fail(message: String): String = JSONObject().put("ok", false).put("error", message).toString()
    private fun result(vararg kv: Pair<String, Any?>): String {
        val o = JSONObject()
        kv.forEach { (k, v) -> o.put(k, v ?: JSONObject.NULL) }
        return ok(o)
    }
    private fun cancelled() = result("ok" to false, "cancelled" to true)

    private fun py(method: String, vararg args: Any?): JSONObject {
        val arr = JSONArray()
        args.forEach { arr.put(it ?: JSONObject.NULL) }
        return JSONObject(PyHost.call(this, method, arr.toString()))
    }

    private fun dispatch(id: String, method: String, argsJson: String) {
        val args = try { JSONArray(argsJson) } catch (_: Exception) { JSONArray() }
        when (method) {
            "pick_usfm_file" -> pickImportFile(id)
            "export_backup" -> exportBackup(id)
            "import_backup" -> importBackup(id)
            "copy_image_png" -> copyImage(id, args.optString(0))
            "save_image_png" -> saveImage(id, args.optString(0), args.optString(1, "verse.png"))
            "get_reminder_settings" -> worker.execute {
                val s = py("reminder_state").optJSONObject("value") ?: JSONObject()
                respond(id, result("enabled" to s.optBoolean("enabled"), "time" to s.optString("time", "08:00"), "supported" to true))
            }
            "set_reminder" -> setReminder(id, args.optBoolean(0), args.optString(1, "08:00"))
            "send_native_notification" -> {
                Reminder.notifyNow(this, args.optString(0), args.optString(1))
                respond(id, ok(true))
            }
            else -> worker.execute {
                if (method == "save_setting" && args.optString(0) == "theme") {
                    val dark = args.optString(1) == "dark"
                    runOnUiThread { applyBars(dark) }
                }
                respond(id, try { PyHost.call(this, method, argsJson) } catch (t: Throwable) { fail("${t.javaClass.simpleName}: ${t.message}") })
            }
        }
    }

    // ---------------------------------------------------------- native: file import
    private fun pickImportFile(id: String) = runOnUiThread {
        pendingPick = { uri ->
            if (uri == null) respond(id, cancelled())
            else worker.execute {
                try {
                    val copy = copyToCache(uri)
                    respond(id, result("ok" to true, "path" to copy.absolutePath))
                } catch (t: Throwable) {
                    respond(id, result("ok" to false, "error" to "copy_failed", "detail" to (t.message ?: t.toString())))
                }
            }
        }
        openDoc.launch(arrayOf("*/*"))
    }

    private fun displayName(uri: Uri): String {
        contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use {
            if (it.moveToFirst()) return it.getString(0) ?: ""
        }
        return uri.lastPathSegment?.substringAfterLast('/') ?: "import"
    }

    private fun copyToCache(uri: Uri): File {
        val dir = File(cacheDir, "imports").apply { deleteRecursively(); mkdirs() }
        var name = displayName(uri).replace(Regex("[\\\\/:*?\"<>|]"), "_").ifBlank { "import" }
        var file = File(dir, name)
        contentResolver.openInputStream(uri)!!.use { input -> file.outputStream().use { input.copyTo(it) } }
        // a file saved without an extension: tell the importer what it is by looking at the first bytes
        if (!name.contains('.')) {
            val head = file.inputStream().use { s -> ByteArray(2).also { s.read(it) } }
            val ext = if (head[0] == 'P'.code.toByte() && head[1] == 'K'.code.toByte()) ".zip" else ".usfm"
            name += ext
            file = File(dir, name).also { file.renameTo(it) }
        }
        return file
    }

    // --------------------------------------------------------- native: backup / restore
    private fun exportBackup(id: String) = worker.execute {
        val reply = py("backup_json")
        if (!reply.optBoolean("ok")) { respond(id, result("ok" to false, "error" to "backup_failed", "detail" to reply.optString("error"))); return@execute }
        val text = reply.optString("value")
        runOnUiThread {
            pendingPick = { uri ->
                if (uri == null) respond(id, cancelled())
                else worker.execute {
                    try {
                        contentResolver.openOutputStream(uri, "wt")!!.use { it.write(text.toByteArray(Charsets.UTF_8)) }
                        respond(id, result("ok" to true, "path" to uri.toString()))
                    } catch (t: Throwable) {
                        respond(id, result("ok" to false, "error" to "write_failed", "detail" to (t.message ?: t.toString())))
                    }
                }
            }
            createJson.launch("bible-app-backup.json")
        }
    }

    private fun importBackup(id: String) = runOnUiThread {
        pendingPick = { uri ->
            if (uri == null) respond(id, cancelled())
            else worker.execute {
                try {
                    val text = contentResolver.openInputStream(uri)!!.use { String(it.readBytes(), Charsets.UTF_8) }
                    val reply = py("restore_json", text)
                    respond(id, reply.toString())
                } catch (t: Throwable) {
                    respond(id, result("ok" to false, "error" to "read_failed", "detail" to (t.message ?: t.toString())))
                }
            }
        }
        openDoc.launch(arrayOf("application/json", "text/plain", "*/*"))
    }

    // ------------------------------------------------------------- native: share image
    private fun saveImage(id: String, dataUrl: String, suggested: String) {
        val bytes = try {
            Base64.decode(dataUrl.substringAfter(',', ""), Base64.DEFAULT)
        } catch (_: Exception) { null }
        if (bytes == null || bytes.isEmpty()) { respond(id, result("ok" to false, "error" to "bad_data")); return }
        val name = suggested.replace(Regex("[\\\\/:*?\"<>|]"), "").ifBlank { "verse.png" }.let { if (it.endsWith(".png", true)) it else "$it.png" }
        runOnUiThread {
            pendingPick = { uri ->
                if (uri == null) respond(id, cancelled())
                else worker.execute {
                    try {
                        contentResolver.openOutputStream(uri, "wt")!!.use { it.write(bytes) }
                        respond(id, result("ok" to true, "path" to uri.toString()))
                    } catch (t: Throwable) {
                        respond(id, result("ok" to false, "error" to "write_failed", "detail" to (t.message ?: t.toString())))
                    }
                }
            }
            createPng.launch(name)
        }
    }

    /** Puts the PNG on the clipboard (saved to Pictures/AmharicBible so other apps can paste it). */
    private fun copyImage(id: String, dataUrl: String) = worker.execute {
        try {
            val bytes = Base64.decode(dataUrl.substringAfter(',', ""), Base64.DEFAULT)
            if (bytes.isEmpty() || Build.VERSION.SDK_INT < 29) { respond(id, result("ok" to false, "error" to "unsupported")); return@execute }
            val values = android.content.ContentValues().apply {
                put(android.provider.MediaStore.Images.Media.DISPLAY_NAME, "verse-${System.currentTimeMillis()}.png")
                put(android.provider.MediaStore.Images.Media.MIME_TYPE, "image/png")
                put(android.provider.MediaStore.Images.Media.RELATIVE_PATH, "Pictures/AmharicBible")
            }
            val uri = contentResolver.insert(android.provider.MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values)!!
            contentResolver.openOutputStream(uri)!!.use { it.write(bytes) }
            runOnUiThread {
                val cm = getSystemService(Context.CLIPBOARD_SERVICE) as android.content.ClipboardManager
                cm.setPrimaryClip(android.content.ClipData.newUri(contentResolver, "verse", uri))
                respond(id, result("ok" to true))
            }
        } catch (t: Throwable) {
            respond(id, result("ok" to false, "error" to "copy_failed", "detail" to (t.message ?: t.toString())))
        }
    }

    // ------------------------------------------------------------- native: reminder
    private fun setReminder(id: String, enabled: Boolean, time: String) {
        if (enabled && Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) runOnUiThread { askNotifications.launch(Manifest.permission.POST_NOTIFICATIONS) }
        worker.execute {
            val saved = py("save_reminder_settings", enabled, time).optJSONObject("value")
            val t = saved?.optString("time", time) ?: time
            Reminder.save(this, enabled, t)
            respond(id, result("ok" to true, "enabled" to enabled, "time" to t, "background_scheduled" to enabled, "background_error" to null))
        }
    }

    /** Keep the Kotlin-side alarm in line with the stored setting (e.g. after a backup restore). */
    private fun syncReminderFromBackend() {
        val s = py("reminder_state").optJSONObject("value") ?: return
        Reminder.save(this, s.optBoolean("enabled"), s.optString("time", "08:00"))
    }

    // ------------------------------------------------------------------- JS interface
    inner class Bridge {
        @JavascriptInterface
        fun call(id: String, method: String, argsJson: String) {
            try {
                dispatch(id, method, argsJson)
            } catch (t: Throwable) {
                respond(id, fail("${t.javaClass.simpleName}: ${t.message}"))
            }
        }

        @JavascriptInterface
        fun print() {
            runOnUiThread {
                val pm = getSystemService(Context.PRINT_SERVICE) as PrintManager
                pm.print(getString(R.string.app_name), web.createPrintDocumentAdapter(getString(R.string.app_name)),
                    PrintAttributes.Builder().build())
            }
        }
    }

    companion object {
        private const val START_URL = "https://appassets.androidplatform.net/assets/web/index.html"
    }
}
