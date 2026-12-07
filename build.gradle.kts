plugins {
    id("com.android.application") version "8.5.2" apply false
    id("org.jetbrains.kotlin.android") version "2.0.20" apply false
    // Runs the Python backend (bible_data.py & co.) inside the app. Supports AGP 7.0 - 8.13 and Python 3.8 - 3.13.
    id("com.chaquo.python") version "16.1.0" apply false
}
