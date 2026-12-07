# Methods the page calls through window.AndroidBridge
-keepclassmembers class app.amharicbible.MainActivity$Bridge {
    @android.webkit.JavascriptInterface <methods>;
}
-dontwarn org.jetbrains.annotations.**
